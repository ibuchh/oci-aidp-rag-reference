# Existing VCN and private browser access

This branch uses the selected OCI API-key profile and region to discover a customer VCN. It creates five private subnets for the GPU, monitoring and apps, model storage, Bastion target, and AIDP workspace plus Lakehouse. It creates a dedicated OCI Bastion. Shared VCNs, route tables and gateways belong to the network team. Terraform receives their OCIDs as inputs.

Use a fresh deployment name and this checkout’s own state. Changing an existing deployment from a managed VCN to a customer VCN is a migration. Review its data retention and rebuild separately.

## Inputs

- OCI API-key profile, subscribed region and workload compartment. The selected profile needs permission to inspect the network compartment, list the VCN and its subnets and use the approved network resources. Network permissions also cover the VCN's OCI DNS resolver and private view used by the AIDP inference zone.
- Existing VCN name or OCID and its owner compartment. Setup lists available VCNs in the selected region across the tenancy root and all active compartments accessible to the OCI profile. The choices include the owner compartment, CIDRs and an OCID suffix. Permission and API failures are reported as an incomplete inventory. Use `--network-compartment-id` to narrow the list or `--vcn-id` to select an exact VCN. Setup never chooses the first result automatically.
- Five network-team-approved IPv4 subnet CIDRs. Use /24 per role for the baseline. Setup checks containment, overlap between requested CIDRs, and overlap with visible subnets in the VCN owner and workload compartments. The network team must also check any subnets in other compartments, connected routes and expected AIDP address usage.
- Existing private route table OCID for each subnet. The same table may be used for multiple roles if approved. Setup checks VCN ownership and rejects a direct internet gateway next hop. Confirm the approved egress for OCI APIs, Ubuntu packages, pinned container images, Python dependencies, and model weights. The stack creates no NAT, service, or internet gateway in this mode. Proxies or private mirrors may require separate bootstrap configuration if they replace direct outbound access.
- Customer-compatible GPU image, one A10.2 VM of capacity, and an SSH key pair. For the Bastion allowlist, enter the operator's public SSH egress IPv4 `/32`, or enter `0.0.0.0/0` explicitly if your policy allows any IPv4 source. Bastion still requires an authorized session and the session's SSH key. Every browser operator needs an authorized OCI identity for Bastion and access to the monitoring SSH account. Use a provisioned key for each operator as required by the customer's access policy.
- The current AIDP setup expects the OCI VCN plus Internet DNS resolver and an unused `inference.lab` zone in that VCN’s default private view. Confirm these before applying. Review private DNS integration separately for a custom resolver or an existing conflicting zone.

## Preview the existing VCN inventory

```bash
./setup.sh --profile CUSTOMER_POC --list-vcns
```

This read-only command lists available VCNs across all READY subscribed regions. Add `--region` to inspect a single region. It writes no configuration or Terraform state.

To include the existing internet, NAT and service gateways for each listed VCN:

```bash
./setup.sh --profile CUSTOMER_POC --region CUSTOMER_REGION --list-vcns --include-gateways
```

Interactive setup also shows these gateways after you select a VCN. Review lifecycle state, enabled or blocked flags, service CIDR labels and the route table references. An existing gateway only serves traffic that has an appropriate route and policy. A route table with an internet gateway next hop remains ineligible for the stack’s private subnets. The report flags compartments it could not inspect. Gateway discovery creates no gateways and changes no routes.


## Generate and review configuration

```bash
./setup.sh --profile CUSTOMER_POC --region CUSTOMER_REGION --name customer-private
python3 scripts/poc.py preflight
./deploy.sh
```

Replace the sample profile, region and name. To narrow VCN discovery or select a specific VCN, add `--network-compartment-id` or `--vcn-id` to setup. At the GPU image prompt, pick an available custom Ubuntu image from the searchable list. Setup queries the tenancy root and all active compartments visible to the selected OCI profile in that region. It shows image names, Ubuntu versions, owner compartments and OCID suffixes. Search by name or choose the manual OCID option for a known image. Setup checks the selected image against the GPU shape and the 200 GiB boot drive. Select an image whose NVIDIA driver, CUDA and DCGM have already been validated on the intended shape.

The wizard records the approved network values in the `private_network` section of the generated config. Preflight uses read-only OCI calls. The deploy preview creates local plans. Dependent plans become available as prerequisite output is created.

Review the plans for five private subnets, no public instance IPs, no new VCN or gateways, and no changes to shared route tables. Follow the [deployment guide](DEPLOYMENT.md) for apply and private AIDP workspace, AI Compute, agent, and RAG steps. The [cleanup guide](CLEANUP.md) governs removal of the new resources.

## Open Grafana and Streamlit

```bash
python3 scripts/open-private-apps.py --config poc-config.json
```

Keep this terminal open and visit **http://localhost:3000** for Grafana and **http://localhost:8502** for Streamlit. The helper creates a short-lived OCI Bastion session to the monitoring VM on TCP 22, verifies the monitoring VM’s host key, and forwards both browser ports over that encrypted SSH connection. The app listeners bind to VM loopback. The browser speaks HTTP locally, while SSH encrypts the connection from the workstation to the VM. The VM needs no public IP, inbound web ports, public DNS, or ACME certificate. A corporate private HTTPS URL or end-to-end browser TLS would use a separate approved DNS and certificate configuration.

Both apps require login. Deployment records the private login files under `deployments/NAME/states/.pocctl/` on the deployment workstation. Share credentials only via the customer's approved secret handling. Press Ctrl+C when done. The helper closes the forwards and deletes the temporary Bastion session.

## Validate

- Grafana loads through the tunnel and displays current inference, GPU and host data.
- Streamlit requires authentication and gets a successful response from private vLLM.
- The monitoring VM has only a private IP. Browser listeners are unavailable through the VM's private VNIC.
- The private AIDP agent and native RAG pass the acceptance cases in [VALIDATION.md](VALIDATION.md).
- Teardown removes the deployed subnets and Bastion after their dependencies and retains the shared VCN, gateways, route tables and network-team DNS resources.
