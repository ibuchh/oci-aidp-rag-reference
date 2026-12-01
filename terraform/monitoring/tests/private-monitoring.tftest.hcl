mock_provider "oci" {}

override_data {
  target = data.terraform_remote_state.shared
  values = {
    outputs = {
      vcn_id              = "ocid1.vcn.oc1.eu-frankfurt-1.existing"
      gpu_subnet_id       = "ocid1.subnet.oc1.eu-frankfurt-1.gpu"
      bastion_subnet_cidr = "10.80.32.0/24"
    }
  }
}

variables {
  compartment_id                  = "ocid1.compartment.oc1..fixture"
  availability_domain             = "fixture:EU-FRANKFURT-1-AD-1"
  image_id                        = "ocid1.image.oc1.eu-frankfurt-1.fixture"
  ssh_public_key_path             = "../vllm/tests/fixture.pub"
  subnet_cidr                     = "10.80.35.0/24"
  private_ip                      = "10.80.35.10"
  existing_private_route_table_id = "ocid1.routetable.oc1.eu-frankfurt-1.monitoring"
}

run "monitoring_is_private_and_bastion_only" {
  command = plan
  assert {
    condition     = length(oci_core_internet_gateway.monitoring) == 0 && length(oci_core_route_table.monitoring) == 0 && oci_core_subnet.monitoring.prohibit_public_ip_on_vnic && !oci_core_instance.monitoring.create_vnic_details[0].assign_public_ip
    error_message = "Private Grafana and Streamlit must not create a public route, subnet, or IP."
  }
  assert {
    condition     = oci_core_subnet.monitoring.route_table_id == var.existing_private_route_table_id && alltrue([for rule in oci_core_security_list.monitoring.ingress_security_rules : rule.source == "10.80.32.0/24" && rule.tcp_options[0].min == 22 && rule.tcp_options[0].max == 22])
    error_message = "The only monitoring VM ingress must be SSH from the Bastion subnet."
  }
  assert {
    condition     = output.grafana_url == "http://localhost:3000" && output.private_apps
    error_message = "The Grafana URL must match the loopback tunnel."
  }
}

run "retain_public_network_in_legacy_mode" {
  command = plan
  variables {
    existing_private_route_table_id = null
  }
  assert {
    condition     = length(oci_core_internet_gateway.monitoring) == 1 && oci_core_instance.monitoring.create_vnic_details[0].assign_public_ip
    error_message = "The legacy monitoring mode retains the public ingress configuration."
  }
}
