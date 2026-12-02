"""Validate inputs and verify shared OCI network resources through read-only calls."""
from concurrent.futures import ThreadPoolExecutor
from ipaddress import ip_network
from itertools import combinations
from subprocess import TimeoutExpired

ROLES = ('bastion', 'gpu', 'storage', 'monitoring', 'workspace')
GATEWAYS = {'internet-gateway': 'Internet gateway', 'nat-gateway': 'NAT gateway',
            'service-gateway': 'Service gateway'}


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


def network_inventory(get, kinds, compartments, vcn_id=None):
    """List paginated network resources across the requested compartments."""
    def list_scope(scope):
        kind, compartment = scope
        args = ('--vcn-id', vcn_id) if vcn_id else ()
        try:
            items = get('network', kind, 'list', '--compartment-id', compartment, *args, '--all')
        except (RuntimeError, TimeoutExpired):
            return kind, compartment, None
        return kind, compartment, items

    scopes = [(kind, compartment) for kind in kinds for compartment in compartments]
    inventory = {kind: {} for kind in kinds}
    skipped = []
    with ThreadPoolExecutor(max_workers=6) as workers:
        for kind, compartment, items in workers.map(list_scope, scopes):
            if items is None:
                skipped.append((kind, compartments[compartment]))
                continue
            for item in items:
                if item['lifecycle-state'] != 'TERMINATED' and (not vcn_id or item.get('vcn-id') == vcn_id):
                    inventory[kind][item['id']] = item
    return inventory, skipped


def list_vcns(get, compartments):
    """List every available VCN in scope, retaining explicit gaps in IAM visibility."""
    inventory, skipped = network_inventory(get, ('vcn',), compartments)
    vcns = [vcn for vcn in inventory['vcn'].values() if vcn['lifecycle-state'] == 'AVAILABLE']
    return sorted(vcns, key=lambda v: (v['display-name'].casefold(), v['id'])), [name for _, name in skipped]


def report_gateways(get, vcn, compartments):
    """Print gateway controls and route references for the selected VCN."""
    compartments = dict(compartments)
    owner = vcn['compartment-id']
    compartments.setdefault(owner, owner)
    inventory, skipped = network_inventory(get, (*GATEWAYS, 'route-table'), compartments, vcn['id'])
    services = {}
    if inventory['service-gateway']:
        try:
            services = {item['id']: item['cidr-block'] for item in get('network', 'service', 'list', '--all')}
        except (RuntimeError, TimeoutExpired):
            print('  OCI service CIDR labels could not be resolved.')
    print(f'  Gateways for {vcn["display-name"]}:')
    for kind, label in GATEWAYS.items():
        gateways = sorted(inventory[kind].values(), key=lambda item: (item.get('display-name') or '', item['id']))
        if not gateways:
            print(f'    {label}: none visible')
        for gateway in gateways:
            flags = [gateway['lifecycle-state']]
            if gateway.get('is-enabled') is not None:
                flags.append('enabled' if gateway['is-enabled'] else 'disabled')
            if gateway.get('block-traffic') is not None:
                flags.append('traffic blocked' if gateway['block-traffic'] else 'traffic allowed')
            scope = compartments.get(gateway['compartment-id'], gateway['compartment-id'])
            name = gateway.get('display-name') or '(unnamed)'
            print(f'    {label}: {name} · {", ".join(flags)} · {scope} · {gateway["id"]}')
            if kind == 'service-gateway':
                labels = [services.get(item['service-id'], item['service-id']) for item in gateway.get('services', [])]
                print(f'      Services: {", ".join(labels) or "none configured"}')
            references = sorted(
                f'{table.get("display-name") or "(unnamed)"} ({table["id"]}): '
                f'{rule.get("destination") or rule.get("cidr-block")}'
                for table in inventory['route-table'].values()
                for rule in table.get('route-rules', [])
                if rule.get('network-entity-id') == gateway['id']
            )
            if not references:
                print('      Route tables: no visible references')
            for reference in references:
                print(f'      Route table: {reference}')
    if skipped:
        failed = ', '.join(f'{kind} in {name}' for kind, name in skipped)
        print(f'    Gateway and route inventory is incomplete. OCI could not list: {failed}.')


def vcn_label(vcn, compartments):
    cidrs = ', '.join(vcn.get('cidr-blocks') or [vcn['cidr-block']])
    owner = vcn['compartment-id']
    return f'{vcn["display-name"]} ({cidrs}) in {compartments.get(owner, owner)} · {vcn["id"][-12:]}'


def report_skipped(region, skipped):
    if skipped:
        print(f'{region}: VCN inventory is incomplete. OCI could not list: {", ".join(skipped)}.')


def discover(wizard, api, cfg, *, network_compartment=None, vcn_id=None, compartments=None):
    get = api.get
    if compartments is None:
        identity = wizard.Discovery(cfg['oci_profile'], cfg['home_region'])
        accessible = identity.get('iam', 'compartment', 'list', '--compartment-id', cfg['tenancy_id'],
                                  '--compartment-id-in-subtree', 'true', '--access-level', 'ACCESSIBLE', '--all')
        compartments = vcn_compartments(wizard, cfg['tenancy_id'], accessible)
    if vcn_id:
        vcn = get('network', 'vcn', 'get', '--vcn-id', vcn_id)
    else:
        scope = compartments
        if network_compartment:
            scope = {network_compartment: compartments.get(network_compartment, network_compartment)}
        vcns, skipped = list_vcns(get, scope)
        report_skipped(cfg['region'], skipped)
        vcn = wizard.choose(f'Existing VCN in {cfg["region"]}', vcns, lambda item: vcn_label(item, compartments))
    if network_compartment and vcn['compartment-id'] != network_compartment:
        raise ValueError('The VCN is outside the specified network compartment.')
    report_gateways(get, vcn, compartments)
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
