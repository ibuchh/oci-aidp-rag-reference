"""Validate inputs and verify shared OCI network resources through read-only calls."""
from concurrent.futures import ThreadPoolExecutor
from ipaddress import ip_network
from itertools import combinations
from subprocess import TimeoutExpired

ROLES = ('bastion', 'gpu', 'storage', 'monitoring', 'workspace')


def validate(settings):
    if not isinstance(settings, dict) or set(settings) != {
            'vcn_id', 'vcn_compartment_id', 'subnet_cidrs', 'route_table_ids'}:
        raise ValueError('private_network requires the VCN, its compartment, five subnet CIDRs and route tables.')
    prefixes = {'vcn_id': ('ocid1.vcn.',), 'vcn_compartment_id': ('ocid1.compartment.', 'ocid1.tenancy.')}
    for field, expected in prefixes.items():
        value = settings[field]
        if not isinstance(value, str) or not value.startswith(expected):
            raise ValueError(f'{field} must be an OCI OCID.')
    cidrs = settings['subnet_cidrs']
    routes = settings['route_table_ids']
    for label, mapping in [('subnet_cidrs', cidrs), ('route_table_ids', routes)]:
        if not isinstance(mapping, dict) or set(mapping) != set(ROLES):
            raise ValueError(f'{label} must have one entry for each of {", ".join(ROLES)}.')
    networks = {role: ip_network(cidr, strict=True) for role, cidr in cidrs.items()}
    for role, network in networks.items():
        # The GPU and monitoring hosts use fixed offsets within their subnets.
        if network.version != 4 or not 16 <= network.prefixlen <= 27:
            raise ValueError(f'{role} needs an IPv4 subnet between /16 and /27.')
    for (role, net), (other, other_net) in combinations(networks.items(), 2):
        if net.overlaps(other_net):
            raise ValueError(f'{role} and {other} subnet CIDRs overlap.')
    if any(not isinstance(route, str) or not route.startswith('ocid1.routetable.')
           for route in routes.values()):
        raise ValueError('Each route table must be an OCI route table OCID.')
    return networks


def verify(settings, get, compartments, owned=()):
    """Check accessible subnet compartments and ensure every selected route stays private."""
    networks = validate(settings)
    vcn = get('network', 'vcn', 'get', '--vcn-id', settings['vcn_id'])
    if vcn['compartment-id'] != settings['vcn_compartment_id'] or vcn['lifecycle-state'] != 'AVAILABLE':
        raise ValueError('Selected VCN must be Available and in the recorded compartment.')
    ranges = [ip_network(cidr) for cidr in vcn.get('cidr-blocks') or [vcn['cidr-block']]]
    for role, network in networks.items():
        if not any(network.subnet_of(parent) for parent in ranges):
            raise ValueError(f'{role} subnet {network} is outside the selected VCN.')
    for compartment in sorted(set(compartments) | {settings['vcn_compartment_id']}):
        for subnet in get('network', 'subnet', 'list', '--compartment-id', compartment,
                          '--vcn-id', vcn['id'], '--all'):
            if subnet['id'] in owned or subnet['lifecycle-state'] == 'TERMINATED':
                continue
            for role, network in networks.items():
                if network.overlaps(ip_network(subnet['cidr-block'])):
                    raise ValueError(f'{role} subnet {network} overlaps existing subnet {subnet["cidr-block"]}.')
    for route_id in sorted(set(settings['route_table_ids'].values())):
        table = get('network', 'route-table', 'get', '--rt-id', route_id)
        if table['vcn-id'] != vcn['id'] or table['lifecycle-state'] != 'AVAILABLE':
            raise ValueError('Every route table must be Available in the selected VCN.')
        if any(rule.get('network-entity-id', '').startswith('ocid1.internetgateway.')
               for rule in table.get('route-rules', [])):
            raise ValueError('A supplied private route table points directly to an internet gateway.')


def vcn_compartments(wizard, tenancy, compartments):
    """Include the root, which OCI omits from ListCompartments results."""
    active = [c for c in compartments if c.get('lifecycle-state') == 'ACTIVE']
    label = wizard.compartment_labels(active)
    return {tenancy: 'Tenancy root', **{item['id']: label(item) for item in active}}


def list_vcns(get, compartments):
    """List every available VCN in scope, retaining explicit gaps in IAM visibility."""
    def in_compartment(compartment):
        try:
            items = get('network', 'vcn', 'list', '--compartment-id', compartment, '--all')
        except (RuntimeError, TimeoutExpired):
            return compartment, None
        return compartment, items

    with ThreadPoolExecutor(max_workers=6) as workers:
        results = list(workers.map(in_compartment, compartments))
    vcns, skipped = {}, []
    for compartment, items in results:
        if items is None:
            skipped.append(compartments[compartment])
            continue
        for vcn in items:
            if vcn['lifecycle-state'] == 'AVAILABLE':
                vcns[vcn['id']] = vcn
    return sorted(vcns.values(), key=lambda v: (v['display-name'].casefold(), v['id'])), skipped


def vcn_label(vcn, compartments):
    cidrs = ', '.join(vcn.get('cidr-blocks') or [vcn['cidr-block']])
    owner = vcn['compartment-id']
    return f'{vcn["display-name"]} ({cidrs}) in {compartments.get(owner, owner)} · {vcn["id"][-12:]}'


def report_skipped(region, skipped):
    if skipped:
        print(f'{region}: VCN inventory is incomplete. OCI could not list: {", ".join(skipped)}.')


def discover(wizard, api, cfg, *, network_compartment=None, vcn_id=None, compartments=None):
    get = api.get
    if vcn_id:
        vcn = get('network', 'vcn', 'get', '--vcn-id', vcn_id)
    else:
        if network_compartment:
            compartments = {network_compartment: (compartments or {}).get(network_compartment, network_compartment)}
        elif compartments is None:
            identity = wizard.Discovery(cfg['oci_profile'], cfg['home_region'])
            accessible = identity.get('iam', 'compartment', 'list', '--compartment-id', cfg['tenancy_id'],
                                      '--compartment-id-in-subtree', 'true', '--access-level', 'ACCESSIBLE', '--all')
            compartments = vcn_compartments(wizard, cfg['tenancy_id'], accessible)
        vcns, skipped = list_vcns(get, compartments)
        report_skipped(cfg['region'], skipped)
        vcn = wizard.choose(f'Existing VCN in {cfg["region"]}', vcns, lambda item: vcn_label(item, compartments))
    if network_compartment and vcn['compartment-id'] != network_compartment:
        raise ValueError('The VCN is outside the specified network compartment.')
    cidrs = {role: wizard.ask(f'Network-approved {role} subnet CIDR') for role in ROLES}
    routes = {}
    default = None
    for role in ROLES:
        route = wizard.ask(f'Existing private route table OCID for {role}', default)
        routes[role] = route
        default = default or route
    result = dict(vcn_id=vcn['id'], vcn_compartment_id=vcn['compartment-id'],
                  subnet_cidrs=cidrs, route_table_ids=routes)
    verify(result, get, [cfg['compartment_id']])
    return result
