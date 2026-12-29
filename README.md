<a name="readme-top"></a>

[![Contributors][contributors-shield]][contributors-url]
[![Forks][forks-shield]][forks-url]
[![Stargazers][stars-shield]][stars-url]
[![Issues][issues-shield]][issues-url]
[![MIT License][license-shield]][license-url]

## About The Project

### Overview

This package was created by factoring out many reusable code artifacts from my [various projects][tailucas-url] over a number of years. Since this work was not a part of a group effort, the test coverage is predictably abysmal :raised_eyebrow: and Python documentation notably absent :expressionless:. For each of my projects, which derive from a common Docker application [found here][baseapp-url], this package provides some specific and relatively powerful features to enable rapid offshoots for new ideas.

The package is organized under `src/tailucas_pylib/` with the following key modules:

* **Core Modules:**
  - `__init__.py`: Application bootstrap with logging, locale, configuration (via `app.conf`), and device name setup. Logs to syslog (UDP) or stdout/stderr. Optionally changes working directory to `WORK_DIR`.
  - `creds.py`: 1Password credential management supporting both [1Password Connect Server](https://github.com/1Password/connect-sdk-python) and [1Password Service Account](https://github.com/1Password/onepassword-sdk-python) modes. Fetches secrets from environment variables or container secrets (`/run/secrets`).
  - `flags.py`: Feature flag checking backed by a 1Password credential item.

* **Application Framework:**
  - `app.py`: Thread base class with ZMQ relay (`ZmqRelay`) and worker (`ZmqWorker`) patterns for inter-thread communication via [ZeroMQ][zmq-url].
  - `threads.py`: Thread nanny with shutdown tracking, graceful termination, and lingering socket cleanup.
  - `handler.py`: Context manager (`exception_handler`) that handles ZMQ connectivity, `ContextTerminated`, `ResourceWarning`, and general exceptions with optional OpenTelemetry exception tracing and graceful shutdown.
  - `process.py`: Signal handler (`SignalHandler`) with subprocess execution (`exec_cmd`) helpers.

* **Communication:**
  - `rabbit.py`: [RabbitMQ][rabbit-url] integration using pika's thread-safe `Connection`, with `MQConnection`, `ZMQListener` (consumes RabbitMQ messages and forwards to ZMQ), and `RabbitMQRelay` (bridges ZMQ to RabbitMQ). `TracingZMQListener` and `TracingRabbitMQRelay` are the trace-aware bridges: a carrier that arrived inside the body is forwarded beside the payload, and re-injected when the relay publishes.
  - `zmq.py`: [ZeroMQ][zmq-url] socket creation, lifecycle management (`Closable`), and graceful context teardown.

* **Observability:**
  - `tracing.py`: OpenTelemetry span error reporting and a guarded provider shutdown, plus the W3C trace-context carrier helpers every application needs to keep one trace across a boundary: `carrier_from_message`, `detach_carrier`, `split_zmq_message`, `extract_context`, `has_remote_parent`, `inject_context`, `inject_into`. A producer injects, a consumer extracts and parents its span, a forwarder re-injects a refreshed context. OpenTelemetry is the optional `monitoring` extra, so the dict-only helpers keep working without it.

* **Utilities:**
  - `data.py`: Builds MessagePack payloads with timestamp and optional data for IPC.
  - `datetime.py`: Timezone-aware timestamp creation, ISO formatting, and Unix timestamp conversion.
  - `device.py`: Dataclass data model (`Device`) for device state with optional fields.
  - `bluetooth.py`: Bluetooth adaptor detection and device ping via `hcitool` / `l2ping`.

* **AWS Integration (`aws/`):**
  - `__init__.py`: Manages cached Boto3 sessions with STS role assumption, credential retrieval from 1Password.
  - `metrics.py`: Posts CloudWatch count metrics with dimensions.

* **Command-line Tools (`tools/`):**
  - `config_interpol.py`: Interpolates a config file with environment variables or an overlay config, outputting the resolved values.
  - `cred_tool.py`: Fetches and displays a 1Password credential read from stdin.
  - `dot_env.py`: Generates a project `.env` from a 1Password item; the only
    supported way to produce one, and it needs no container (`uvx --from
    'tailucas-pylib[creds]==0.10.1' dot_env`). Refuses duplicate keys, escapes
    for compose, writes atomically at 0600, and can `--check`/`--lint`.
  - `yaml_interpol.py`: Processes YAML templates, substituting values from configuration sections.
  - `aws_configure.py`: Generates AWS CLI configuration files from 1Password-stored credentials.

<p align="right">(<a href="#readme-top">back to top</a>)</p>

### Built With

Technologies that help make this package useful:

[![1Password][1p-shield]][1p-url]
[![Amazon AWS][aws-shield]][aws-url]
[![uv][uv-shield]][uv-url]
[![Python][python-shield]][python-url]
[![RabbitMQ][rabbit-shield]][rabbit-url]
[![ZeroMQ][zmq-shield]][zmq-url]

Also:

* [MessagePack][msgpack-url]

![GitHub](https://img.shields.io/static/v1?style=for-the-badge&message=GitHub&color=181717&logo=GitHub&logoColor=FFFFFF&label=)

* [Botoflow][botoflow-url]

Core Technologies:
- **Python 3.13+** - Primary runtime
- **1Password Connect/Service Account** - Credential management
- **ZeroMQ** - Inter-process communication
- **RabbitMQ** - Message queuing
- **MessagePack** - Binary serialization
- **Pydantic** - Data validation and modeling
- **OpenTelemetry** - Error tracking and monitoring

AWS Integration:
- **Boto3** - AWS SDK
- **CloudWatch** - Metrics and monitoring
- **Simple Workflow Service** - Workflow orchestration (deprecated)

Development Tools:
- **uv** - Dependency management

<p align="right">(<a href="#readme-top">back to top</a>)</p>


<!-- GETTING STARTED -->
## Getting Started

Here is some detail about the intended use of this package.

### Prerequisites

A [Python][python-url] project or runtime environment. Since this project is already initialized with [uv][uv-url] dependency management, I recommend that you continue to use it. Beyond the Python dependencies defined in the [configuration](pyproject.toml), the package init carries a hardcoded dependency on [1Password][1p-url] in order to function. Unless you want this and are effectively extending my [base project][baseapp-url], you're likely better off forking this package and cutting out what you do not need.

### Installation

This package is published to the [Python Package index](https://pypi.org/project/tailucas-pylib/) from time to time.

### Updating dependencies

Dependency upgrades are driven entirely by [uv][uv-url]; [uv.lock](uv.lock) is the single source of truth for resolved versions. The full upgrade is four commands, also available as `make update`:

```sh
# upgrade every package in the lockfile (core deps, all extras, all groups)
uv lock --upgrade

# install everything the project defines from the new resolution
uv sync --all-extras --all-groups

# verify the lockfile and the environment match pyproject.toml
uv lock --check
uv sync --check --all-extras --all-groups

# verify the package still builds with the pinned build backend
uv build
```

Narrower and favourite-option variants of the resolution step (`uv lock`):

| Goal | Command |
| --- | --- |
| Upgrade one package | `uv lock --upgrade-package boto3` |
| Upgrade one dependency group (`lint`, `test`, `dev`) | `uv lock --upgrade-group test` |
| Preview without writing | `uv lock --upgrade --dry-run` |
| Ignore cached index data | `uv lock --upgrade --refresh` (or `--no-cache`) |
| Allow pre-releases | `uv lock --upgrade --prerelease allow` (env: `UV_PRERELEASE=allow`) |
| Prefer oldest resolvable versions (lower-bound audit only, `--dry-run`; oldest releases fail to build on 3.14) | `uv lock --upgrade --resolution lowest-direct --dry-run` |
| Freeze to a release date (supply-chain safety) | `uv lock --upgrade --exclude-newer 2026-10-01` |
| Upgrade uv itself | `uv self update` |

Two things are outside `uv lock`'s reach:

- **Version bounds.** `uv lock --upgrade` only selects versions satisfying the bounds in [pyproject.toml](pyproject.toml). Widen a bound in the same change when a newer release falls outside it (for example `boto3>=1.43.123`), otherwise that dependency silently stops moving.
- **The build backend.** `uv_build` is pinned in `[build-system]`, is not recorded in `uv.lock`, and is resolved only at build time. Bump it by hand to the current uv release line and re-verify `uv build` plus the publish path (`uvx --from build pyproject-build --outdir dist .`).

Then bump the patch `version` in [pyproject.toml](pyproject.toml) (repo convention for dependency-only changes; a breaking change needs a minor bump) and run the gate from [Testing](#testing) — `make lint test` covers the lint gates and the core suite.

<p align="right">(<a href="#readme-top">back to top</a>)</p>

<!-- USAGE EXAMPLES -->
## Usage

I have [various projects][tailucas-url] that use this tool chain. For example, my [Base Project](https://github.com/tailucas/base-app) which can be run stand-alone but also serves as my [Docker base image](https://hub.docker.com/repository/docker/tailucas/base-app/tags?page=1&ordering=last_updated) from which other projects are derived.

<p align="right">(<a href="#readme-top">back to top</a>)</p>

<!-- TESTING -->
## Testing

Tests use [pytest](https://docs.pytest.org/) with coverage. Some tests exercise live services (1Password Connect Server or Service Account, AWS session setup) when the `OP_CONNECT_HOST`, `OP_CONNECT_TOKEN`, `OP_VAULT` and `OP_SERVICE_ACCOUNT_TOKEN` environment variables are configured; they skip automatically when 1Password credentials are not available (for example in CI). For deterministic results regardless of the ambient environment, the suite pins `TZ=UTC` and `APP_NAME=test` itself (see [conftest.py](conftest.py)).

### Quick run (all extras)

```sh
uv sync --all-extras
uv run pytest
```

### Extras matrix

Optional dependencies are organized as extras (`aws`, `creds`, `monitoring`, `mq`). Using a [Hatch matrix](https://hatch.pypa.io/latest/config/environment/advanced/#matrix), the full test suite also runs against every combination of these extras: 32 environments, each installing the package with only that combination's dependencies.

```sh
# list the 32 test environments
uv run hatch env show
# run the whole matrix (stops at the first failing environment)
uv run hatch run test:run
# run a single combination
uv run hatch run test.aws-no-creds-no-monitoring-mq:run
# remove all cached test environments
uv run hatch env prune
```

Tests that require an unavailable optional dependency skip themselves via `pytest.importorskip`, so every combination runs as much of the suite as its installed extras allow. Per-environment coverage data is written to `.coverage.<env-name>`.

Note that when 1Password credentials are configured, a full matrix run executes the live 1Password tests many times over, and the 1Password service-account API rate limit is shared across them. An occasional `RateLimitExceeded` failure during a full run is transient; re-run the affected environment to confirm.

<p align="right">(<a href="#readme-top">back to top</a>)</p>

<!-- LICENSE -->
## License

Distributed under the MIT License. See [LICENSE](LICENSE) for more information.

<p align="right">(<a href="#readme-top">back to top</a>)</p>

<!-- ACKNOWLEDGMENTS -->
## Acknowledgments

* [Template on which this README is based](https://github.com/othneildrew/Best-README-Template)

<p align="right">(<a href="#readme-top">back to top</a>)</p>

<!-- MARKDOWN LINKS & IMAGES -->
<!-- https://www.markdownguide.org/basic-syntax/#reference-style-links -->
[contributors-shield]: https://img.shields.io/github/contributors/tailucas/pylib.svg?style=for-the-badge
[contributors-url]: https://github.com/tailucas/pylib/graphs/contributors
[forks-shield]: https://img.shields.io/github/forks/tailucas/pylib.svg?style=for-the-badge
[forks-url]: https://github.com/tailucas/pylib/network/members
[stars-shield]: https://img.shields.io/github/stars/tailucas/pylib.svg?style=for-the-badge
[stars-url]: https://github.com/tailucas/pylib/stargazers
[issues-shield]: https://img.shields.io/github/issues/tailucas/pylib.svg?style=for-the-badge
[issues-url]: https://github.com/tailucas/pylib/issues
[license-shield]: https://img.shields.io/github/license/tailucas/pylib.svg?style=for-the-badge
[license-url]: https://github.com/tailucas/pylib/blob/master/LICENSE

[baseapp-url]: https://github.com/tailucas/base-app
[tailucas-url]: https://github.com/tailucas

[1p-url]: https://developer.1password.com/docs/connect/
[1p-shield]: https://img.shields.io/static/v1?style=for-the-badge&message=1Password&color=0094F5&logo=1Password&logoColor=FFFFFF&label=
[aws-url]: https://aws.amazon.com/
[aws-shield]: https://img.shields.io/static/v1?style=for-the-badge&message=Amazon+AWS&color=232F3E&logo=Amazon+AWS&logoColor=FFFFFF&label=
[botoflow-url]: https://github.com/boto/botoflow
[msgpack-url]: https://msgpack.org/
[uv-url]: https://docs.astral.sh/uv/
[uv-shield]: https://img.shields.io/static/v1?style=for-the-badge&message=uv&color=60A5FA&logo=uv&logoColor=FFFFFF&label=
[python-url]: https://www.python.org/
[python-shield]: https://img.shields.io/static/v1?style=for-the-badge&message=Python&color=3776AB&logo=Python&logoColor=FFFFFF&label=
[rabbit-url]: https://www.rabbitmq.com/
[rabbit-shield]: https://img.shields.io/static/v1?style=for-the-badge&message=RabbitMQ&color=FF6600&logo=RabbitMQ&logoColor=FFFFFF&label=
[zmq-url]: https://zeromq.org/
[zmq-shield]: https://img.shields.io/static/v1?style=for-the-badge&message=ZeroMQ&color=DF0000&logo=ZeroMQ&logoColor=FFFFFF&label=
