# Security policy

## Reporting a vulnerability

Do not open a public issue for a suspected vulnerability, and never paste real
credentials, CSMS URLs, charge point ids or network details into an issue.

Use GitHub's private vulnerability reporting on this repository
(Security → Advisories → Report a vulnerability). Include:

- the affected version or commit,
- what an attacker can do and from where (network position),
- a minimal reproduction with synthetic values.

## Scope

In scope: the proxy itself (`ocpp_proxy.py`), the deployment assets in this
repository (Dockerfile, systemd units, Kubernetes manifests, scripts) and the
documentation where it would lead an operator into an insecure setup.

Out of scope: the charge point firmware, the vendor CSMS, Home Assistant and
its OCPP integration, and any issue that requires the attacker to already have
the operator's credentials.

## Supported versions

The latest release on `main` receives fixes. Older tags are not supported;
the proxy is a single file with one pinned dependency, so upgrading is cheap.

## What we never need from you

- a working CSMS token or password,
- a public address of your proxy or Home Assistant,
- your charge point id or serial number.

A sanitized log (`OCPP_SHADOW_CPID=example_charger`, example.com host names) is
enough for almost every report. See [docs/security.md](docs/security.md) for the
threat model and the deployment hardening checklist.
