# Changelog

Format: [Keep a Changelog](https://keepachangelog.com). Versions: [SemVer](https://semver.org).

## [Unreleased]

### Added
- Backend with ten modules, two migrations and a PostgreSQL job queue.
- Alerts for failing notifications, unusual use and webhooks that were switched off; webhook contents in the contract.
- Alerts to the staff by mail and Telegram, a page for alerts and failed jobs, and a watch from outside.
- Feature flags with an emergency switch, and settings per product; both SDKs keep the last answer during an outage.
- Two-step verification with recovery codes, mail about sign-ins from new devices, bounce and complaint handling.
- Nightly backup that is restored and compared, rollback check, contract check, image scan and SBOM in CI.
- Dashboard for users and staff in Persian and English.
- Python and TypeScript SDKs, version 0.1.0 (not published to a registry).
- Container image, Render blueprint, CI, encrypted backup and tested restore.

### Changed
- Administration needs two-step verification instead of a Google sign-in (`WP_ADMIN_LOGIN_METHODS=totp`).
- Reasons that staff write are kept apart from the audit log and are erased together with the user.

### Fixed
- An older release starts on a newer, compatible database. Not possible for commits before migration `0002`.
- Waiting jobs of a long batch could run twice.
- Product staff saw planned maintenance of other products; administrators could suspend each other.
