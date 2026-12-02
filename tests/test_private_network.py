"""Exercise private input validation without contacting OCI."""
import copy
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
import private_network


class PrivateNetwork(unittest.TestCase):
    def setUp(self):
        self.vcn = 'ocid1.vcn.oc1.eu-frankfurt-1.fixture'
        self.owner = 'ocid1.compartment.oc1..network'
        self.workload = 'ocid1.compartment.oc1..workload'
        self.route = 'ocid1.routetable.oc1.eu-frankfurt-1.private'
        self.settings = {
            'vcn_id': self.vcn,
            'vcn_compartment_id': self.owner,
            'subnet_cidrs': {role: f'10.80.{index}.0/24'
                             for index, role in enumerate(private_network.ROLES)},
            'route_table_ids': dict.fromkeys(private_network.ROLES, self.route),
        }
        self.subnets = {self.workload: [], self.owner: []}
        self.route_rules = []

    def get(self, *args):
        if args[:3] == ('network', 'vcn', 'get'):
            return {'id': self.vcn, 'compartment-id': self.owner,
                    'lifecycle-state': 'AVAILABLE', 'cidr-blocks': ['10.80.0.0/21']}
        if args[:3] == ('network', 'subnet', 'list'):
            return self.subnets[args[4]]
        if args[:3] == ('network', 'route-table', 'get'):
            return {'vcn-id': self.vcn, 'lifecycle-state': 'AVAILABLE', 'route-rules': self.route_rules}
        raise AssertionError(args)

    def verify(self, owned=()):
        private_network.verify(self.settings, self.get, [self.workload], owned)

    def test_uses_selected_vcn_and_route(self):
        self.verify()

    def test_rejects_cidr_outside_vcn(self):
        self.settings['subnet_cidrs']['storage'] = '10.81.0.0/24'
        with self.assertRaisesRegex(ValueError, 'outside'):
            self.verify()

    def test_rejects_overlap_in_network_compartment_and_allows_owned_retry(self):
        self.subnets[self.owner] = [{'id': 'owned', 'lifecycle-state': 'AVAILABLE',
                                     'cidr-block': self.settings['subnet_cidrs']['monitoring']}]
        with self.assertRaisesRegex(ValueError, 'overlaps existing'):
            self.verify()
        self.verify(owned={'owned'})

    def test_rejects_overlapping_requested_subnets(self):
        settings = copy.deepcopy(self.settings)
        settings['subnet_cidrs']['monitoring'] = settings['subnet_cidrs']['gpu']
        with self.assertRaisesRegex(ValueError, 'CIDRs overlap'):
            private_network.validate(settings)

    def test_rejects_internet_gateway_as_route_target(self):
        self.route_rules.append({'network-entity-id': 'ocid1.internetgateway.oc1.eu-frankfurt-1.fixture'})
        with self.assertRaisesRegex(ValueError, 'internet gateway'):
            self.verify()


    def test_vcn_inventory_includes_root_and_shared_compartments(self):
        root = 'ocid1.tenancy.oc1..fixture'
        compartments = {root: 'Tenancy root', self.owner: 'Network', self.workload: 'Workloads'}
        root_vcn = {'id': 'root-vcn', 'display-name': 'Shared', 'compartment-id': root,
                    'cidr-blocks': ['10.70.0.0/16'], 'lifecycle-state': 'AVAILABLE'}
        shared_vcn = {'id': self.vcn, 'display-name': 'Shared', 'compartment-id': self.owner,
                      'cidr-blocks': ['10.80.0.0/21'], 'lifecycle-state': 'AVAILABLE'}
        deleted_vcn = dict(shared_vcn, id='deleted-vcn', **{'lifecycle-state': 'TERMINATED'})

        def get(*args):
            self.assertEqual(args[:4], ('network', 'vcn', 'list', '--compartment-id'))
            self.assertEqual(args[-1], '--all')
            if args[4] == self.workload:
                raise RuntimeError('NotAuthorizedOrNotFound')
            return {root: [root_vcn], self.owner: [shared_vcn, deleted_vcn]}[args[4]]

        vcns, skipped = private_network.list_vcns(get, compartments)
        self.assertCountEqual(vcns, [root_vcn, shared_vcn])
        self.assertEqual(skipped, ['Workloads'])
        self.assertIn('in Network', private_network.vcn_label(shared_vcn, compartments))


    def test_gateway_inventory_shows_route_references_and_visibility_gaps(self):
        vcn = {'id': self.vcn, 'display-name': 'Shared', 'compartment-id': self.owner}
        compartments = {self.owner: 'Network', self.workload: 'Workloads'}
        lifecycle = {'vcn-id': self.vcn, 'lifecycle-state': 'AVAILABLE'}
        igw = dict(lifecycle, id='igw', **{'display-name': 'public', 'compartment-id': self.owner,
                                          'is-enabled': False})
        nat = dict(lifecycle, id='nat', **{'display-name': 'outbound', 'compartment-id': self.owner,
                                          'block-traffic': True})
        services = dict(lifecycle, id='sgw', services=[{'service-id': 'fra'}],
                        **{'display-name': 'services', 'compartment-id': self.workload,
                           'block-traffic': False})
        table = dict(lifecycle, id='rt', **{'display-name': 'private routes', 'route-rules': [
            {'network-entity-id': 'nat', 'destination': '0.0.0.0/0'},
            {'network-entity-id': 'sgw', 'destination': 'all-fra-services'},
        ]})
        records = {('internet-gateway', self.owner): [igw], ('nat-gateway', self.owner): [
            nat, dict(nat, id='different-vcn', **{'vcn-id': 'other'})],
            ('service-gateway', self.workload): [services], ('route-table', self.owner): [table]}

        def get(*args):
            if args == ('network', 'service', 'list', '--all'):
                return [{'id': 'fra', 'cidr-block': 'all-fra-services'}]
            self.assertEqual(args[5:], ('--vcn-id', self.vcn, '--all'))
            if (args[1], args[4]) == ('nat-gateway', self.workload):
                raise RuntimeError('NotAuthorizedOrNotFound')
            return records.get((args[1], args[4]), [])

        with redirect_stdout(StringIO()) as output:
            private_network.report_gateways(get, vcn, compartments)
        report = output.getvalue()
        self.assertIn('Internet gateway: public · AVAILABLE, disabled', report)
        self.assertIn('NAT gateway: outbound · AVAILABLE, traffic blocked', report)
        self.assertIn('Service gateway: services · AVAILABLE, traffic allowed · Workloads', report)
        self.assertIn('Services: all-fra-services', report)
        self.assertIn('Route table: private routes (rt): 0.0.0.0/0', report)
        self.assertIn('nat-gateway in Workloads', report)
        self.assertNotIn('different-vcn', report)
