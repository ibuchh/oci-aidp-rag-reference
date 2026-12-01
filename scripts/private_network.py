"""Validate inputs and verify shared OCI network resources through read-only calls."""
from ipaddress import ip_network
from itertools import combinations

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


def discover(wizard, api, cfg, *, network_compartment=None, vcn_id=None):
    get = api.get
    if vcn_id:
        vcn = get('network', 'vcn', 'get', '--vcn-id', vcn_id)
    else:
        compartment = network_compartment or cfg['compartment_id']
        vcns = get('network', 'vcn', 'list', '--compartment-id', compartment, '--all')
        vcn = wizard.choose('Existing VCN', [v for v in vcns if v['lifecycle-state'] == 'AVAILABLE'],
                            lambda v: f'{v["display-name"]} ({", ".join(v.get("cidr-blocks") or [v["cidr-block"]])})')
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
