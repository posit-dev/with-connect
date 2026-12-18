# with-connect

A CLI tool and GitHub Action for running Posit Connect in Docker and executing commands against it.

## Installation

Install as a tool using `uv` (recommended):

```bash
uv tool install git+https://github.com/posit-dev/with-connect.git
```

Or install from a local clone for development:

```bash
git clone https://github.com/posit-dev/with-connect.git
cd with-connect
uv tool install -e .
```

## Requirements

- Python 3.13+, or `uv`
- Docker. `with-connect` uses `DOCKER_HOST` if it is set, otherwise the socket of the current Docker context (`docker context ls`), so Docker Desktop, Colima, and OrbStack work without extra setup.
- A valid Posit Connect license file

## Usage

### Basic Usage

Run Posit Connect with default settings:

```bash
with-connect
```

This will:
1. Pull the specified Posit Connect Docker image
2. Start a container with your license file mounted
3. Wait for Connect to start
4. Print `CONNECT_SERVER`, `CONTAINER_ID`, and, unless you use `--skip-bootstrap`, `CONNECT_API_KEY`
5. Leave the container running until you run `with-connect --stop CONTAINER_ID` with the printed ID

### Running Commands

Execute a command against the running Connect instance:

```bash
with-connect -- rsconnect deploy manifest .
```

By default, commands after `--` are executed with `CONNECT_API_KEY` and `CONNECT_SERVER` environment variables set.

**Important:** When using the CLI, if you need to run multiple commands or reference the `CONNECT_API_KEY` and `CONNECT_SERVER` environment variables, you must wrap your command in `bash -c` with single quotes:

```bash
with-connect -- bash -c 'curl -f -H "Authorization: Key $CONNECT_API_KEY" $CONNECT_SERVER/__api__/v1/content'
```

Without `bash -c`, the environment variables would be evaluated before `with-connect` defines them.

When Connect returns a short-lived bootstrap key, with-connect creates an
administrator and uses that user's API key. The authentication provider must
allow user creation through the API, and
`Authentication.AdminsCanIssueAPIKeys` must be `true`. If the provider requires
an external user search, such as LDAP with search enabled, with-connect stops
with an error. For providers that allow user creation and require an external
user ID, with-connect generates one.

For the default configuration, with-connect enables creation of confirmed
users. If you provide `--config`, set `Server.AllowConfirmedUsers = true` in
that file for password authentication. You can also set it with
`-e CONNECT_SERVER_ALLOWCONFIRMEDUSERS=true`.

If your workflow manages its own credentials, use `--skip-bootstrap` or set
the action input `skip-bootstrap: true`. With this option, with-connect waits
for the HTTP server to start and leaves the bootstrap and user confirmation
settings to your configuration. It does not create a user or an API key.
Start-only mode prints only `CONNECT_SERVER` and `CONTAINER_ID`. Commands
receive `CONNECT_SERVER` without an inherited `CONNECT_API_KEY`. Supply your
credentials in the command if necessary.

### Options

| Option        | Default                 | Description                                                                                                          |
|---------------|-------------------------|----------------------------------------------------------------------------------------------------------------------|
| `--version`   | `release`               | Posit Connect version. Use "latest" or "release" for the most recent version, or specify a version like "2024.08.0". |
| `--license`   | `./rstudio-connect.lic` | Path to license file. This file must exist and be a valid Connect license.                                           |
| `--image`     |                         | Container image to use, including tag (e.g., `posit/connect:2025.12.0`). Overrides `--version`.                      |
| `--config`    |                         | Path to optional rstudio-connect.gcfg configuration file                                                             |
| `--skip-bootstrap` | `false` | Start Connect without requesting an API key. |
| `--port`      | `3939`                  | Port to map the Connect container to. If not given and 3939 is in use, a free port is chosen, so multiple Connect instances can run at once. `CONNECT_SERVER` has the port in use. |
| `-e`, `--env` |                         | Environment variables to pass to the Docker container (format: KEY=VALUE). Can be specified multiple times.          |
| `--docker-timeout` | `120`           | Seconds to wait for each Docker API call, such as creating the container. Falls back to the `DOCKER_CLIENT_TIMEOUT` environment variable. |
| `--stop`      |                         | Stop a running Connect container by ID, or use `CONTAINER_ID` env var if not specified.                              |

Example:

```bash
with-connect --version 2024.08.0 --license /path/to/license.lic -- rsconnect deploy manifest .
```

Passing environment variables to the Docker container:

```bash
with-connect -e MY_VAR=value -e ANOTHER_VAR=123 -- rsconnect deploy manifest .
```

You can use this to override Connect server configuration by passing in `CONNECT_` prefixed variables, following https://docs.posit.co/connect/admin/appendix/configuration/#environment-variables.

with-connect reads Connect's service log from the container's output to tell when Connect has started, so it sets `CONNECT_LOGGING_SERVICELOG=STDOUT` and `CONNECT_LOGGING_SERVICELOGLEVEL=INFO`. These take precedence over the `[Logging]` section of a `--config` file. To override them anyway, pass them with `-e`.

If you need env vars that are useful for the command running after `--`, just set them in the environment from which you call `with-connect`: the command will inherit that environment.

### Start-Only Mode

If you omit the command after `--`, Connect will start and remain running. The tool outputs shell variables you can use to interact with Connect:

```bash
with-connect --license ./rstudio-connect.lic
# Outputs:
# CONNECT_API_KEY=...
# CONNECT_SERVER=http://localhost:3939
# CONTAINER_ID=...
```

You can eval the output to set the variables in your shell:

```bash
eval "$(with-connect --license ./rstudio-connect.lic)"
export CONNECT_API_KEY CONNECT_SERVER CONTAINER_ID
curl -H "Authorization: Key $CONNECT_API_KEY" $CONNECT_SERVER/__api__/v1/content

# Stop Connect when done (--stop without argument uses $CONTAINER_ID)
with-connect --stop
```

This is useful when you need to run multiple commands or use other tools against the running Connect instance.

## GitHub Actions

This project contains a GitHub Action for use in CI/CD workflows. Use the `@main` tag to reference the action.

You will need to store your Posit Connect license file as a GitHub secret (e.g., `CONNECT_LICENSE_FILE`).

### GitHub Action Inputs

The GitHub Action supports the following inputs:

| Input         | Required | Default   | Description                                                                                   |
|---------------|----------|-----------|-----------------------------------------------------------------------------------------------|
| `license`     | Yes      |           | Posit Connect license file contents (store as a GitHub secret)                                |
| `version`     | No       | `release` | Posit Connect version                                                                         |
| `image`       | No       |           | Container image to use, including tag (e.g., `posit/connect:2025.12.0`). Overrides `version`. |
| `config-file` | No       |           | Path to rstudio-connect.gcfg configuration file                                               |
| `port`        | No       | `3939`    | Port to map the Connect container to. If not given and 3939 is in use, a free port is chosen. The `CONNECT_SERVER` output has the port in use. |
| `skip-bootstrap` | No | `false` | Start Connect without requesting an API key. |
| `quiet`       | No       | `false`   | Suppress image pull progress and the Connect logs shown while Connect starts                  |
| `docker-timeout` | No    | `120`     | Seconds to wait for each Docker API call, such as creating the container                      |
| `env`         | No       |           | Environment variables to pass to Docker container (one per line, format: KEY=VALUE)           |
| `command`     | No       |           | Command to run against Connect (omit for start-only mode)                                     |
| `stop`        | No       |           | Container ID to stop (use instead of starting a new container)                                |

### GitHub Action Outputs

When no `command` is provided (start-only mode), the action sets these outputs:

| Output            | Description                              |
|-------------------|------------------------------------------|
| `CONNECT_API_KEY` | Connect API key for authentication. Omitted when `skip-bootstrap` is true. |
| `CONNECT_SERVER`  | Connect server URL (e.g., `http://localhost:3939`) |
| `CONTAINER_ID`    | Docker container ID (use with `stop` input to stop the container) |

### Deploy a Connect Manifest

```yaml
name: Integration tests with Connect
on:
  push:
    branches: [main]

jobs:
  deploy:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v5

      - name: Test deployment
        uses: posit-dev/with-connect@main
        with:
          version: 2025.09.0
          license: ${{ secrets.CONNECT_LICENSE_FILE }}
          command: rsconnect deploy manifest .
```

### Multiline Commands in GitHub Actions

Unlike the CLI, the GitHub Action automatically wraps commands in `bash -c`, so you can write multiline commands naturally without explicit wrapping:

```yaml
- name: Run multiple commands
  uses: posit-dev/with-connect@main
  with:
    version: 2025.09.0
    license: ${{ secrets.CONNECT_LICENSE_FILE }}
    command: |
      echo "Starting deployment"
      rsconnect deploy manifest .
      curl -f -H "Authorization: Key $CONNECT_API_KEY" $CONNECT_SERVER/__api__/v1/content
      echo "Deployment complete"
```

By default, the `$CONNECT_API_KEY` and `$CONNECT_SERVER` environment variables are available within your commands.

**Note:** For single-line commands with special characters (like `$` or quotes), wrap the entire command in single quotes to prevent YAML parsing issues:

```yaml
- name: Single line with special characters
  uses: posit-dev/with-connect@main
  with:
    version: 2025.09.0
    license: ${{ secrets.CONNECT_LICENSE_FILE }}
    command: 'curl -f -H "Authorization: Key $CONNECT_API_KEY" $CONNECT_SERVER/__api__/v1/content'
```

### Set Environment Variables

```yaml
- name: Test deployment with custom env vars
  uses: posit-dev/with-connect@main
  with:
    version: 2025.09.0
    license: ${{ secrets.CONNECT_LICENSE_FILE }}
    env: |
      MY_VAR=value
      ANOTHER_VAR=123
    command: rsconnect deploy manifest .
```

### Specify a Custom Container Image

```yaml
- name: Test deployment with custom image
  uses: posit-dev/with-connect@main
  with:
    image: rstudio/rstudio-connect:jammy-2025.09.0
    license: ${{ secrets.CONNECT_LICENSE_FILE }}
    command: rsconnect deploy manifest .
```

### Multi-Step Workflows (Start-Only Mode)

For workflows that need to run multiple steps against Connect, or use other actions with the running instance, use start-only mode:

```yaml
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v5

      # Start Connect without a command - it will keep running
      - name: Start Connect
        id: connect
        uses: posit-dev/with-connect@main
        with:
          version: 2025.09.0
          license: ${{ secrets.CONNECT_LICENSE_FILE }}

      # Use the outputs in subsequent steps
      - name: Deploy content
        run: rsconnect deploy manifest .
        env:
          CONNECT_API_KEY: ${{ steps.connect.outputs.CONNECT_API_KEY }}
          CONNECT_SERVER: ${{ steps.connect.outputs.CONNECT_SERVER }}

      # Use another action with Connect
      - name: Run integration tests
        uses: some-other-action@v1
        with:
          connect-url: ${{ steps.connect.outputs.CONNECT_SERVER }}
          api-key: ${{ steps.connect.outputs.CONNECT_API_KEY }}

      # Stop Connect when done
      - name: Stop Connect
        uses: posit-dev/with-connect@main
        with:
          stop: ${{ steps.connect.outputs.CONTAINER_ID }}
```

## Minimum Version

Posit Connect 2022.10.0 or later is required. Earlier versions did not have the bootstrap endpoint used in this utility.
