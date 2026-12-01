mock_provider "oci" {}

variables {
  compartment_id      = "ocid1.compartment.oc1..fixture"
  availability_domain = "fixture:EU-FRANKFURT-1-AD-1"
  admin_cidr          = "192.0.2.88/32"
  existing_vcn_id     = "ocid1.vcn.oc1.eu-frankfurt-1.existing"
  private_subnet_cidrs = {
    bastion = "10.80.32.0/24"
    gpu     = "10.80.33.0/24"
    storage = "10.80.34.0/24"
  }
  private_route_table_ids = {
    bastion = "ocid1.routetable.oc1.eu-frankfurt-1.admin"
    gpu     = "ocid1.routetable.oc1.eu-frankfurt-1.egress"
    storage = "ocid1.routetable.oc1.eu-frankfurt-1.storage"
  }
}

run "reuse_customer_vcn_and_routes" {
  command = plan
  assert {
    condition     = length(oci_core_vcn.poc) == 0 && length(oci_core_route_table.private) == 0 && length(oci_core_nat_gateway.poc) == 0 && length(oci_core_service_gateway.poc) == 0
    error_message = "The existing VCN and its gateways and route tables must remain outside stack ownership."
  }
  assert {
    condition     = alltrue([for subnet in [oci_core_subnet.bastion, oci_core_subnet.gpu, oci_core_subnet.storage] : subnet.vcn_id == var.existing_vcn_id && subnet.prohibit_public_ip_on_vnic])
    error_message = "The shared stack must add only private subnets to the selected VCN."
  }
  assert {
    condition     = oci_core_subnet.bastion.route_table_id == var.private_route_table_ids.bastion && oci_core_subnet.gpu.route_table_id == var.private_route_table_ids.gpu && oci_core_subnet.storage.route_table_id == var.private_route_table_ids.storage
    error_message = "Each subnet must use its network-team-provided route table."
  }
}

run "retain_managed_network_in_legacy_mode" {
  command = plan
  variables {
    existing_vcn_id = null
  }
  override_data {
    target = data.oci_core_services.oracle[0]
    values = {
      services = [{ id = "ocid1.service.oc1..fixture", cidr_block = "all-fra-services-in-oracle-services-network" }]
    }
  }
  assert {
    condition     = length(oci_core_vcn.poc) == 1 && length(oci_core_nat_gateway.poc) == 1 && length(oci_core_service_gateway.poc) == 1
    error_message = "The legacy network mode still provisions its own VCN and egress gateways."
  }
}
