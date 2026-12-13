# ZEVIX Complete Bundle v0.3.6

This is a single uploadable archive containing the installable ZEVIX v0.3.6 server package, source files, tests, admin/customer dashboard pages, feature matrix, security model, test report, production checklist, roadmap, and a copy of the dashboard pages for preview.

## Installability

The installer files remain at the ZIP root. Extract the entire ZIP into `/root/zevix-vps-server` on the VPS and run `bash install.sh` from that directory only after verifying the archive checksum and reviewing the release notes.

## Root files

- `install.sh`, `start.sh`, `stop.sh`: installation and service management
- `server.py`, `oauth_auth.py`, `platform_api.py`, `platform_adapters.py`: application backend
- `dashboard.html`, `platform.html`: admin and platform UI pages
- `tests/`: automated regression tests
- `README.md`, `CHANGELOG.md`, `TEST_REPORT.md`, `FEATURE_MATRIX.md`, `SECURITY_MODEL.md`, `PRODUCTION_RELEASE_CHECKLIST.md`: operational documentation

## Additional bundle folders

- `docs/`: prior audit and approved next-phase roadmap
- `preview/`: browser-preview copies of the dashboard pages; these are sample UI and do not themselves connect to a live VPS

## Important limitations

A passing local test suite is not a production security certification. Live Google OAuth requires Google credentials and an approved HTTPS domain. Payment automation requires a verified merchant integration. Customer hosting requires a separate compute provider/hypervisor and isolated build infrastructure. Cloudflare WAF/DDoS settings, external backup storage, independent security review and live deployment tests remain launch prerequisites. Do not advertise the service or accept customer payments until those integrations and tests are complete.
