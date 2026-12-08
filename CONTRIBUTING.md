# Contributing

Thanks for helping. This project is intentionally small: one Python file, one
test script, deployment assets and documentation.

## Before you open a pull request

1. Run the tests:

   ```sh
   python3 -m venv .venv
   .venv/bin/pip install websockets==12.0
   .venv/bin/python selftest.py
   ```

2. Check the shell scripts and the container:

   ```sh
   shellcheck scripts/*.sh
   docker build -t ocpp-proxy:local .
   ```

3. Keep the documentation in sync. Every setting lives in
   [docs/configuration.md](docs/configuration.md), every new deployment target
   needs a page under `docs/`, and behaviour changes go to `CHANGELOG.md`.

## Rules

- No credentials, tokens, real CSMS host names, charge point ids, serial
  numbers or household network details, in code, tests, docs or commit
  messages. Use `example.com` and documentation address ranges (`192.0.2.0/24`,
  `198.51.100.0/24`, `203.0.113.0/24`).
- Behaviour that touches routing or the policy needs a test in `selftest.py`.
- Keep the proxy dependency-free apart from `websockets`; configuration comes
  from the environment, never from a file format of its own (except the JSON
  policy document).
- Do not add a second command owner. The policy exists to keep exactly one
  system in charge of charging.

## Commit messages

Short imperative subject, then why the change exists. Reference the issue when
there is one. Do not add tool or assistant attribution lines.
