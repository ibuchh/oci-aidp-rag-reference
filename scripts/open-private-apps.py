#!/usr/bin/env python3
"""Open local browser ports to private Grafana and Streamlit via verified Bastion SSH."""
import argparse
from pathlib import Path
import subprocess

from configure_public_apps import host_context
from hosts import Access
from inference_stack import ROOT, PocError
from poc import read_config, target_check


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=ROOT/'poc-config.json')
    config = read_config(parser.parse_args().config)
    if not config.get('private_network'):
        raise PocError('This command is for deployments configured with private_network.')
    target_check(config)
    lab, context, known = host_context(config)
    if context['monitoring'].get('private_apps', {}).get('value') is not True:
        raise PocError('Terraform outputs do not identify a private monitoring deployment.')
    with Access(lab, context, 'monitoring', known) as monitor:
        print('Grafana: http://localhost:3000\nStreamlit: http://localhost:8502\n'
              'Keep this terminal open. Ctrl+C closes both forwards and the Bastion session.', flush=True)
        subprocess.run([*monitor.ssh_options(), '-o', 'ExitOnForwardFailure=yes', '-N',
                        '-L', '127.0.0.1:3000:127.0.0.1:3000',
                        '-L', '127.0.0.1:8502:127.0.0.1:8502', 'ubuntu@127.0.0.1'], check=True)


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        pass
    except (PocError, OSError, ValueError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error)) from None
