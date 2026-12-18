import base64
import hashlib
import hmac
import io
import json
import os
import re
import urllib.error
import subprocess
import sys
import tempfile
import tomllib
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import MagicMock, Mock, patch

import docker
import main
import requests


def test_license_file_not_exists():
    result = subprocess.run(
        [sys.executable, "main.py", "--license", "/nonexistent/path/license.lic"],
        capture_output=True,
        text=True,
    )

    assert result.returncode == 1
    assert "Error: License file does not exist:" in result.stderr
    assert "/nonexistent/path/license.lic" in result.stderr


def test_config_file_not_exists():
    with tempfile.NamedTemporaryFile(mode="w", suffix=".lic", delete=False) as f:
        license_file = f.name

    try:
        result = subprocess.run(
            [
                sys.executable,
                "main.py",
                "--license",
                license_file,
                "--config",
                "/nonexistent/path/config.gcfg",
            ],
            capture_output=True,
            text=True,
        )

        assert result.returncode == 1
        assert "Error: Config file does not exist:" in result.stderr
        assert "/nonexistent/path/config.gcfg" in result.stderr
    finally:
        os.unlink(license_file)


def test_license_file_with_tilde_expansion():
    result = subprocess.run(
        [sys.executable, "main.py", "--license", "~/nonexistent-license.lic"],
        capture_output=True,
        text=True,
    )

    assert result.returncode == 1
    assert "Error: License file does not exist:" in result.stderr
    home_path = os.path.expanduser("~")
    assert home_path in result.stderr


def test_license_warning_does_not_fail_startup():
    # Connect 2023.09.0 and older log this warning even when they still
    # serve requests, so the bootstrap 402 is the signal instead
    mock_container = MagicMock()
    mock_container.logs.return_value = (
        b'level=warning msg="Unable to obtain a valid license: Your RStudio Connect license has expired."\n'
        b'level=info msg="Starting HTTP server on :3939"\n'
    )

    result = main.wait_for_http_server(mock_container, timeout=1.0, poll_interval=0.1)

    assert result is True


def test_license_warning_waits_until_timeout():
    mock_container = MagicMock()
    mock_container.logs.return_value = b'level=warning msg="Unable to obtain a valid license"\n'

    result = main.wait_for_http_server(mock_container, timeout=0.2, poll_interval=0.05)

    assert result is False


def test_valid_license_http_server_starts():
    mock_container = MagicMock()
    mock_container.logs.return_value = b"Starting HTTP server on [::]:3939"

    result = main.wait_for_http_server(mock_container, timeout=1.0, poll_interval=0.1)

    assert result is True
    mock_container.stop.assert_not_called()


def test_startup_logs_are_streamed_to_stderr():
    mock_container = MagicMock()
    mock_container.logs.side_effect = [
        b"Starting Posit Connect v2025.09.0\nLoading conf",
        b"Starting Posit Connect v2025.09.0\nLoading config\n",
        b"Starting Posit Connect v2025.09.0\nLoading config\nStarting HTTP server on [::]:3939\n",
    ]
    stdout, stderr = io.StringIO(), io.StringIO()
    startup_logs = main.ContainerLogs(mock_container)

    with redirect_stdout(stdout), redirect_stderr(stderr):
        result = main.wait_for_http_server(
            mock_container, timeout=1.0, poll_interval=0.01, startup_logs=startup_logs
        )

    assert result is True
    assert stdout.getvalue() == ""
    # Each line appears once, a partial line waits until it is complete,
    # and the version line is still reported
    assert stderr.getvalue() == (
        "Starting Posit Connect v2025.09.0\n"
        "Running Posit Connect v2025.09.0\n"
        "Loading config\n"
        "Starting HTTP server on [::]:3939\n"
    )


def test_startup_logs_quiet():
    mock_container = MagicMock()
    mock_container.logs.return_value = b"Starting Posit Connect v2025.09.0\nStarting HTTP server on [::]:3939\n"
    stderr = io.StringIO()

    with redirect_stderr(stderr):
        result = main.wait_for_http_server(
            mock_container,
            timeout=1.0,
            poll_interval=0.01,
            startup_logs=main.ContainerLogs(mock_container, quiet=True),
        )

    assert result is True
    assert stderr.getvalue() == "Running Posit Connect v2025.09.0\n"


def test_container_logs_dump_prints_only_unseen_lines():
    mock_container = MagicMock()
    mock_container.logs.side_effect = [b"one\ntw", b"one\ntwo\nthree\n"]
    startup_logs = main.ContainerLogs(mock_container)
    stderr = io.StringIO()

    with redirect_stderr(stderr):
        startup_logs.poll()
        startup_logs.dump()

    assert stderr.getvalue() == "one\n\nContainer logs (continued):\ntwo\nthree\n"


def test_container_logs_dump_prints_nothing_when_all_shown():
    mock_container = MagicMock()
    mock_container.logs.return_value = b"one\ntwo\n"
    startup_logs = main.ContainerLogs(mock_container)
    stderr = io.StringIO()

    with redirect_stderr(stderr):
        startup_logs.poll()
        startup_logs.dump()

    assert stderr.getvalue() == "one\ntwo\n"


def test_get_docker_tag_latest():
    assert main.get_docker_tag("latest") == ("ghcr.io/posit-dev/connect", "latest")


def test_get_docker_tag_release():
    assert main.get_docker_tag("release") == ("ghcr.io/posit-dev/connect", "latest")


def test_get_docker_tag_preview():
    assert main.get_docker_tag("preview") == ("ghcr.io/posit-dev/connect-preview", "daily")


def test_get_docker_tag_ghcr_version():
    # 2026.04 and later: ghcr.io/posit-dev/connect with bare version
    assert main.get_docker_tag("2026.04.0") == ("ghcr.io/posit-dev/connect", "2026.04.0")
    assert main.get_docker_tag("2026.05.1") == ("ghcr.io/posit-dev/connect", "2026.05.1")
    assert main.get_docker_tag("2027.01.0") == ("ghcr.io/posit-dev/connect", "2027.01.0")


def test_get_docker_tag_jammy_version():
    # Pre-cutover jammy era (2023.07 - 2026.03): legacy Docker Hub jammy- prefix
    assert main.get_docker_tag("2026.03.0") == ("rstudio/rstudio-connect", "jammy-2026.03.0")
    assert main.get_docker_tag("2025.09.0") == ("rstudio/rstudio-connect", "jammy-2025.09.0")
    assert main.get_docker_tag("2024.01.0") == ("rstudio/rstudio-connect", "jammy-2024.01.0")
    assert main.get_docker_tag("2023.07.0") == ("rstudio/rstudio-connect", "jammy-2023.07.0")


def test_get_docker_tag_bionic_version():
    assert main.get_docker_tag("2023.06.0") == ("rstudio/rstudio-connect", "bionic-2023.06.0")
    assert main.get_docker_tag("2023.01.0") == ("rstudio/rstudio-connect", "bionic-2023.01.0")
    assert main.get_docker_tag("2022.09.0") == ("rstudio/rstudio-connect", "bionic-2022.09.0")


def test_get_docker_tag_old_version():
    assert main.get_docker_tag("2022.08.0") == ("rstudio/rstudio-connect", "2022.08.0")
    assert main.get_docker_tag("2021.12.0") == ("rstudio/rstudio-connect", "2021.12.0")


def test_get_docker_tag_invalid_format():
    assert main.get_docker_tag("jammy") == ("rstudio/rstudio-connect", "jammy")
    assert main.get_docker_tag("custom-tag") == ("rstudio/rstudio-connect", "custom-tag")


def test_container_env_forces_service_log_to_stdout():
    # Startup detection reads "Starting HTTP server on" from stdout, so the
    # service log must go there at INFO level whatever --config says.
    env = main.build_container_env("secret", None)
    assert env["CONNECT_BOOTSTRAP_ENABLED"] == "true"
    assert env["CONNECT_BOOTSTRAP_SECRETKEY"] == "secret"
    assert env["CONNECT_LOGGING_SERVICELOG"] == "STDOUT"
    assert env["CONNECT_LOGGING_SERVICELOGLEVEL"] == "INFO"


def test_container_env_allows_provisioning_confirmed_users():
    env = main.build_container_env("secret", None)
    assert env["CONNECT_SERVER_ALLOWCONFIRMEDUSERS"] == "true"


def test_container_env_preserves_custom_confirmation_policy():
    env = main.build_container_env("secret", None, custom_config=True)
    assert "CONNECT_SERVER_ALLOWCONFIRMEDUSERS" not in env
    env = main.build_container_env(
        "secret", ["CONNECT_SERVER_ALLOWCONFIRMEDUSERS=true"], custom_config=True
    )
    assert env["CONNECT_SERVER_ALLOWCONFIRMEDUSERS"] == "true"


def test_container_env_user_vars_override_defaults():
    env = main.build_container_env(
        "secret",
        ["CONNECT_LOGGING_SERVICELOG=STDERR", "MY_VAR=a=b", "IGNORED"],
    )
    assert env["CONNECT_LOGGING_SERVICELOG"] == "STDERR"
    assert env["MY_VAR"] == "a=b"
    assert "IGNORED" not in env


def test_force_amd64_legacy_rstudio_images():
    # Legacy rstudio/* on Docker Hub and ghcr.io/rstudio/* mirrors are
    # amd64-only and need the pin.
    assert main._force_amd64("rstudio/rstudio-connect") is True
    assert main._force_amd64("rstudio/rstudio-connect-preview") is True
    assert main._force_amd64("ghcr.io/rstudio/rstudio-connect") is True
    assert main._force_amd64("ghcr.io/rstudio/rstudio-connect-preview") is True


def test_force_amd64_modern_images():
    # Modern ghcr.io/posit-dev/* and posit/* images ship multi-arch
    # manifests.
    assert main._force_amd64("ghcr.io/posit-dev/connect") is False
    assert main._force_amd64("ghcr.io/posit-dev/connect-preview") is False
    assert main._force_amd64("posit/connect") is False
    assert main._force_amd64("posit/connect-preview") is False


def test_extract_server_version():
    logs = 'time="2025-11-06T13:05:18.626Z" level=info msg="Starting Posit Connect v2025.09.0"'
    assert main.extract_server_version(logs) == "2025.09.0"


def test_extract_server_version_multiple_lines():
    logs = '''time="2025-11-06T13:05:18.626Z" level=info msg="Starting Posit Connect v2024.08.0"
time="2025-11-06T13:05:18.790Z" level=info msg="Starting HTTP server on [::]:3939"'''
    assert main.extract_server_version(logs) == "2024.08.0"


def test_extract_server_version_not_found():
    logs = 'time="2025-11-06T13:05:18.626Z" level=info msg="Some other message"'
    assert main.extract_server_version(logs) is None


def test_extract_server_version_dev():
    logs = 'time="2025-11-06T13:05:18.626Z" level=info msg="Starting Posit Connect v2025.11.0-dev+29-gd0db52662c"'
    assert main.extract_server_version(logs) == "2025.11.0-dev+29-gd0db52662c"


def test_is_port_open_retries_until_port_opens():
    # Docker Desktop refuses connections briefly after the container starts
    refused = ConnectionRefusedError("Connection refused")
    with patch.object(
        main.socket, "create_connection", side_effect=[refused, refused, MagicMock()]
    ) as create_connection:
        result = main.is_port_open("localhost", 3939, timeout=5.0, poll_interval=0.01)

    assert result is True
    assert create_connection.call_count == 3


def test_is_port_open_times_out_on_closed_port():
    # Bind and close a socket to get a port that nothing is listening on
    with main.socket.socket() as s:
        s.bind(("localhost", 0))
        port = s.getsockname()[1]

    start = main.time.monotonic()
    result = main.is_port_open("localhost", port, timeout=0.5, poll_interval=0.05)
    elapsed = main.time.monotonic() - start

    assert result is False
    assert 0.4 <= elapsed < 5.0


def test_is_port_open_stops_when_container_exits():
    mock_container = MagicMock()
    mock_container.status = "exited"

    with patch.object(main.socket, "create_connection") as create_connection:
        result = main.is_port_open(
            "localhost", 3939, timeout=30.0, container=mock_container
        )

    assert result is False
    mock_container.reload.assert_called_once()
    create_connection.assert_not_called()


def test_local_image_usage():
    mock_args = Mock()
    mock_args.version = "2024.08.0"
    mock_args.license = "test.lic"
    mock_args.config = None
    mock_args.quiet = False

    mock_client = MagicMock()
    mock_image = MagicMock()
    mock_client.images.get.return_value = mock_image

    base_image, tag = main.get_docker_tag(mock_args.version)
    image_name = f"{base_image}:{tag}"

    try:
        mock_client.images.get(image_name)
        should_pull = False
    except docker.errors.ImageNotFound:
        should_pull = True

    assert should_pull is False


def test_release_always_pulls():
    mock_args = Mock()
    mock_args.version = "release"

    should_pull = mock_args.version in ("latest", "release", "preview")
    assert should_pull is True


def test_preview_always_pulls():
    mock_args = Mock()
    mock_args.version = "preview"

    should_pull = mock_args.version in ("latest", "release", "preview")
    assert should_pull is True


def test_custom_port():
    result = subprocess.run(
        [sys.executable, "main.py", "--help"],
        capture_output=True,
        text=True,
    )

    assert "--port" in result.stdout
    assert "default: 3939" in result.stdout


def test_image_and_version_exclusive():
    with tempfile.NamedTemporaryFile(mode="w", suffix=".lic", delete=False) as f:
        license_file = f.name

    try:
        result = subprocess.run(
            [
                sys.executable,
                "main.py",
                "--license",
                license_file,
                "--image",
                "rstudio/rstudio-connect:jammy-2025.09.0",
                "--version",
                "2024.08.0",
            ],
            capture_output=True,
            text=True,
        )

        assert result.returncode == 1
        assert "Cannot specify both 'image' and 'version'" in result.stderr
    finally:
        os.unlink(license_file)


def test_image_without_tag():
    base_image, tag, used_default = main.parse_image_spec("rstudio/rstudio-connect")
    assert base_image == "rstudio/rstudio-connect"
    assert tag == "latest"
    assert used_default is True


def test_image_with_tag():
    base_image, tag, used_default = main.parse_image_spec("rstudio/rstudio-connect:jammy-2025.09.0")
    assert base_image == "rstudio/rstudio-connect"
    assert tag == "jammy-2025.09.0"
    assert used_default is False


def test_stop_argument_in_help():
    """Test that --stop argument is available."""
    result = subprocess.run(
        [sys.executable, "main.py", "--help"],
        capture_output=True,
        text=True,
    )

    assert "--stop" in result.stdout
    assert "CONTAINER_ID" in result.stdout


def parse_with_argv(*args):
    with patch.object(sys, "argv", ["with-connect", *args]):
        return main.parse_args()


def parse_exit(*args):
    """Run parse_args expecting it to exit. Returns the exit code and all output."""
    output = io.StringIO()
    with patch.object(sys, "argv", ["with-connect", *args]), redirect_stdout(output), redirect_stderr(output):
        try:
            main.parse_args()
        except SystemExit as e:
            return e.code, output.getvalue()
    raise AssertionError("parse_args did not exit")


def test_port_zero_is_rejected():
    code, output = parse_exit("--port", "0")

    assert code == 2
    assert "0 is not a valid port" in output


def test_port_above_range_is_rejected():
    code, output = parse_exit("--port", "70000")

    assert code == 2
    assert "70000 is not a valid port" in output


def test_port_not_a_number_is_rejected():
    code, output = parse_exit("--port", "abc")

    assert code == 2
    assert "invalid port value: 'abc'" in output


def test_port_range_limits_are_accepted():
    assert parse_with_argv("--port", "1").port == 1
    assert parse_with_argv("--port", "65535").port == 65535


def test_port_defaults_to_none():
    assert parse_with_argv().port is None


def test_is_port_free():
    with main.socket.socket(main.socket.AF_INET, main.socket.SOCK_STREAM) as s:
        s.bind(("", 0))
        s.listen()
        port = s.getsockname()[1]
        assert main.is_port_free(port) is False
    assert main.is_port_free(port) is True


def test_help_explains_how_to_stop():
    code, output = parse_exit("--help")
    help_text = " ".join(output.split())

    assert code == 0
    assert "Stop it later with: with-connect --stop CONTAINER_ID" in help_text
    assert "exported CONTAINER_ID" in help_text


def test_command_after_separator():
    args = parse_with_argv("--port", "4000", "--", "start", "--json")

    assert args.port == 4000
    assert args.command == ["start", "--json"]


def test_no_command_without_separator():
    assert parse_with_argv("--quiet").command == []


def test_separator_without_command_is_rejected():
    code, output = parse_exit("--quiet", "--")

    assert code == 2
    assert "no command given after --" in output


def test_missing_command_fails_before_starting_connect():
    with tempfile.NamedTemporaryFile(suffix=".lic") as license_file:
        with patch.object(main.docker, "from_env") as from_env:
            output = io.StringIO()
            argv = ["with-connect", "--license", license_file.name, "--", "no-such-command-xyz"]
            with patch.object(sys, "argv", argv), redirect_stderr(output):
                result_code = main.run()

    assert result_code == 127
    assert "command not found: no-such-command-xyz" in output.getvalue()
    from_env.assert_not_called()


def test_check_command():
    assert main.check_command(sys.executable) is None
    with redirect_stderr(io.StringIO()):
        assert main.check_command("no-such-command-xyz") == 127
        assert main.check_command("./no-such-script.sh") == 127


def test_check_command_not_executable():
    with tempfile.TemporaryDirectory() as tmpdir:
        script = os.path.join(tmpdir, "script.sh")
        with open(script, "w") as f:
            f.write("#!/bin/sh\n")
        os.chmod(script, 0o644)

        output = io.StringIO()
        with redirect_stderr(output):
            assert main.check_command(script) == 126
            with patch.dict(os.environ, {"PATH": tmpdir}):
                assert main.check_command("script.sh") == 126
        assert "permission denied" in output.getvalue()


def test_check_command_empty_path_entry_searches_current_directory():
    with tempfile.TemporaryDirectory() as tmpdir:
        with open(os.path.join(tmpdir, "script.sh"), "w") as f:
            f.write("#!/bin/sh\n")
        os.chmod(os.path.join(tmpdir, "script.sh"), 0o644)

        cwd = os.getcwd()
        os.chdir(tmpdir)
        try:
            with patch.dict(os.environ, {"PATH": os.pathsep}), redirect_stderr(io.StringIO()):
                assert main.check_command("script.sh") == 126
        finally:
            os.chdir(cwd)


def test_check_command_directory():
    with tempfile.TemporaryDirectory() as tmpdir:
        os.mkdir(os.path.join(tmpdir, "subdir"))

        with redirect_stderr(io.StringIO()):
            # Running a directory by path is a permission error
            assert main.check_command(os.path.join(tmpdir, "subdir")) == 126
            # A PATH search skips directories
            with patch.dict(os.environ, {"PATH": tmpdir}):
                assert main.check_command("subdir") == 127


def test_stop_nonexistent_container():
    """Test that --stop with nonexistent container returns error."""
    result = subprocess.run(
        [sys.executable, "main.py", "--stop", "nonexistent_container_id"],
        capture_output=True,
        text=True,
    )

    assert result.returncode == 1
    assert "Container not found" in result.stderr


def test_stop_connect_container_signals_connect():
    container = MagicMock()
    container.exec_run.return_value = (0, b"")

    main.stop_connect_container(container)

    container.exec_run.assert_called_once_with(
        ["pkill", "-TERM", "-f", main.CONNECT_PROCESS_PATTERN]
    )
    container.wait.assert_called_once_with(timeout=10)
    container.stop.assert_not_called()


def test_stop_mode_signals_connect():
    client = MagicMock()
    container = client.containers.get.return_value
    container.exec_run.return_value = (0, b"")
    with (
        patch.object(sys, "argv", ["with-connect", "--stop", "abc123"]),
        patch.object(main.docker, "from_env", return_value=client),
        redirect_stderr(io.StringIO()),
    ):
        assert main.run() == 0

    container.exec_run.assert_called_once_with(
        ["pkill", "-TERM", "-f", main.CONNECT_PROCESS_PATTERN]
    )


def run_ready_connect(*args):
    client = MagicMock()
    container = client.containers.create.return_value
    container.id = "test-container"
    container.exec_run.return_value = (0, b"")
    stdout = io.StringIO()
    with tempfile.NamedTemporaryFile(suffix=".lic") as license_file:
        argv = ["with-connect", "--license", license_file.name, "--port", "4567", *args]
        with (
            patch.object(sys, "argv", argv),
            patch.dict(os.environ, CONNECT_API_KEY="ambient"),
            patch.object(main, "docker_client", return_value=client),
            patch.object(main, "ensure_image"),
            patch.object(main, "is_port_open", return_value=True),
            patch.object(main, "wait_for_http_server", return_value=True) as ready,
            patch.object(main, "get_api_key", return_value="key") as bootstrap,
            patch.object(main.subprocess, "run", return_value=Mock(returncode=0)) as command,
            redirect_stderr(io.StringIO()),
            redirect_stdout(stdout),
        ):
            assert main.run() == 0

    ready.assert_called_once()
    return client.containers.create, bootstrap, command, stdout.getvalue()


def test_command_mode_signals_connect_after_command():
    create, bootstrap, command, _ = run_ready_connect("--", "true")
    bootstrap.assert_called_once()
    assert command.call_args.kwargs["env"]["CONNECT_API_KEY"] == "key"
    create.return_value.exec_run.assert_called_once_with(
        ["pkill", "-TERM", "-f", main.CONNECT_PROCESS_PATTERN]
    )


def test_skip_bootstrap_start_only():
    create, bootstrap, command, stdout = run_ready_connect("--skip-bootstrap", "-e", "CUSTOM=yes")
    bootstrap.assert_not_called()
    command.assert_not_called()
    assert create.call_args.kwargs["environment"] == {
        "CONNECT_LOGGING_SERVICELOG": "STDOUT",
        "CONNECT_LOGGING_SERVICELOGLEVEL": "INFO",
        "CUSTOM": "yes",
    }
    assert stdout.splitlines() == ["CONNECT_SERVER=http://localhost:4567", "CONTAINER_ID=test-container"]
    create.return_value.exec_run.assert_not_called()


def test_skip_bootstrap_command():
    create, bootstrap, command, stdout = run_ready_connect("--skip-bootstrap", "--", "true")
    bootstrap.assert_not_called()
    env = command.call_args.kwargs["env"]
    assert env["CONNECT_SERVER"] == "http://localhost:4567"
    assert "CONNECT_API_KEY" not in env
    assert stdout == ""
    create.return_value.exec_run.assert_called_once()


def test_stop_connect_container_falls_back_when_connect_not_signaled():
    # pkill exits 1 when nothing matches and 127 when it isn't installed
    for exit_code in (1, 127):
        container = MagicMock()
        container.exec_run.return_value = (exit_code, b"")

        main.stop_connect_container(container)

        container.wait.assert_not_called()
        container.stop.assert_called_once_with(timeout=2)


def test_stop_connect_container_falls_back_on_errors():
    exec_failure = MagicMock()
    exec_failure.exec_run.side_effect = docker.errors.APIError("container is not running")
    wait_timeout = MagicMock()
    wait_timeout.exec_run.return_value = (0, b"")
    wait_timeout.wait.side_effect = requests.exceptions.ReadTimeout("Read timed out.")

    for container in (exec_failure, wait_timeout):
        main.stop_connect_container(container)

        container.stop.assert_called_once_with(timeout=2)


def _decode_segment(segment):
    return json.loads(base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4)))


def test_make_bootstrap_jwt():
    secret = os.urandom(32)
    token = main.make_bootstrap_jwt(secret, now=1000)
    header, claims, signature = token.split(".")
    assert _decode_segment(header) == {"alg": "HS256", "typ": "JWT"}
    # Connect rejects the token unless iss, aud, and scope match exactly
    assert _decode_segment(claims) == {
        "iss": "rsconnect-python",
        "aud": "rsconnect",
        "scope": "bootstrap",
        "iat": 1000,
        "exp": 1900,
    }
    expected = hmac.new(secret, f"{header}.{claims}".encode(), hashlib.sha256).digest()
    assert signature == base64.urlsafe_b64encode(expected).rstrip(b"=").decode()
    assert "=" not in token


def _http_error(url, code, body=b""):
    return urllib.error.HTTPError(url, code, "error", {}, io.BytesIO(body))


def test_post_bootstrap_uses_v1():
    response = MagicMock()
    response.__enter__.return_value.read.return_value = b'{"api_key": "abc"}'
    with patch("urllib.request.urlopen", return_value=response) as urlopen:
        assert main.post_bootstrap("http://localhost:3939", "tok") == {"api_key": "abc"}
    request = urlopen.call_args.args[0]
    assert request.full_url == "http://localhost:3939/__api__/v1/bootstrap"
    assert request.get_method() == "POST"
    assert request.get_header("Authorization") == "Connect-Bootstrap tok"


def test_post_bootstrap_falls_back_to_experimental():
    response = MagicMock()
    response.__enter__.return_value.read.return_value = b'{"api_key": "abc"}'
    with patch(
        "urllib.request.urlopen",
        side_effect=[_http_error("u", 404), response],
    ) as urlopen:
        assert main.post_bootstrap("http://localhost:3939", "tok") == {"api_key": "abc"}
    urls = [call.args[0].full_url for call in urlopen.call_args_list]
    assert urls == [
        "http://localhost:3939/__api__/v1/bootstrap",
        "http://localhost:3939/__api__/v1/experimental/bootstrap",
    ]


def test_post_bootstrap_raises_on_other_errors():
    with patch(
        "urllib.request.urlopen",
        side_effect=_http_error("u", 401, b'{"error": "invalid jwt"}'),
    ) as urlopen:
        try:
            main.post_bootstrap("http://localhost:3939", "tok")
            assert False, "Expected RuntimeError"
        except RuntimeError as e:
            assert "401" in str(e)
            assert "invalid jwt" in str(e)
    # A non-404 error should not trigger the experimental fallback
    assert urlopen.call_count == 1


def test_bootstrap_principal_provisions_deployment_key():
    user_guid = "12345678-1234-1234-1234-123456789abc"
    responses = [
        {"api_key": "bootstrap-key", "expires": "2026-12-09T18:00:00Z"},
        {"authentication": {"external_user_id": False, "external_user_search": False}},
        {"guid": user_guid},
        {"key": "deployment-key"},
    ]
    with patch("urllib.request.urlopen") as urlopen:
        urlopen.side_effect = [io.BytesIO(json.dumps(response).encode()) for response in responses]
        api_key = main.get_api_key("c2VjcmV0", MagicMock(), "http://localhost:3939")

    assert api_key == "deployment-key"
    bootstrap, settings, user, key = [call.args[0] for call in urlopen.call_args_list]
    assert bootstrap.full_url == "http://localhost:3939/__api__/v1/bootstrap"
    assert settings.full_url == "http://localhost:3939/__api__/server_settings"
    assert settings.get_header("Authorization") == "Key bootstrap-key"
    assert user.full_url == "http://localhost:3939/__api__/v1/users"
    assert key.full_url == f"http://localhost:3939/__api__/v1/users/{user_guid}/keys"
    for request in (user, key):
        assert request.get_method() == "POST"
        assert request.get_header("Authorization") == "Key bootstrap-key"
        assert request.get_header("Content-type") == "application/json"
    account = json.loads(user.data)
    assert re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_.]{2,63}", account["username"])
    assert account["password"]
    assert account["__confirmed"] is True
    assert account["user_role"] == "administrator"
    assert "external_id" not in account
    assert json.loads(key.data) == {"name": "with-connect"}


def test_bootstrap_principal_provisions_external_id_when_required():
    responses = [
        {"authentication": {"external_user_id": True, "external_user_search": False}},
        {"guid": "user-guid"},
        {"key": "user-key"},
    ]
    with patch("urllib.request.urlopen") as urlopen:
        urlopen.side_effect = [io.BytesIO(json.dumps(response).encode()) for response in responses]
        assert main.create_deployment_key("http://localhost:3939", "bootstrap-key") == "user-key"
    account = json.loads(urlopen.call_args_list[1].args[0].data)
    assert account["external_id"]
    assert account["external_id"] != account["username"]


def test_bootstrap_principal_rejects_external_user_search():
    responses = [
        {"api_key": "bootstrap-key", "expires": "2026-12-09T18:00:00Z"},
        {"authentication": {"external_user_id": True, "external_user_search": True}},
    ]
    container = MagicMock()
    container.logs.return_value = b""
    with patch(
        "urllib.request.urlopen",
        side_effect=[io.BytesIO(json.dumps(response).encode()) for response in responses],
    ) as urlopen:
        try:
            main.get_api_key("c2VjcmV0", container, "http://localhost:3939")
        except RuntimeError as e:
            assert "requires an existing external user" in str(e)
        else:
            raise AssertionError("Expected external search to be rejected")
    assert urlopen.call_count == 2


def test_bootstrap_principal_rejects_missing_authentication_capabilities():
    with patch("urllib.request.urlopen", return_value=io.BytesIO(b'{"authentication": {}}')) as urlopen:
        try:
            main.create_deployment_key("http://localhost:3939", "bootstrap-key")
        except RuntimeError as e:
            assert "missing authentication capabilities" in str(e)
        else:
            raise AssertionError("Expected missing capabilities to be rejected")
    assert urlopen.call_count == 1


def test_bootstrap_principal_explains_user_creation_failure():
    settings = b'{"authentication": {"external_user_id": false, "external_user_search": false}}'
    with patch(
        "urllib.request.urlopen",
        side_effect=[io.BytesIO(settings), _http_error("http://localhost:3939/__api__/v1/users", 400)],
    ):
        try:
            main.create_deployment_key("http://localhost:3939", "bootstrap-key")
        except RuntimeError as e:
            assert "Server.AllowConfirmedUsers" in str(e)
        else:
            raise AssertionError("Expected Connect to refuse the deployment user")


def test_legacy_bootstrap_returns_existing_user_key():
    response = io.BytesIO(b'{"api_key": "legacy-key"}')
    with patch(
        "urllib.request.urlopen",
        side_effect=[_http_error("u", 404), response],
    ) as urlopen:
        assert main.get_api_key("c2VjcmV0", MagicMock(), "http://localhost:3939") == "legacy-key"

    assert [call.args[0].full_url for call in urlopen.call_args_list] == [
        "http://localhost:3939/__api__/v1/bootstrap",
        "http://localhost:3939/__api__/v1/experimental/bootstrap",
    ]


def test_bootstrap_principal_fails_if_connect_refuses_the_deployment_key():
    server_url = "http://localhost:3939"
    key_path = "v1/users/12345678-1234-1234-1234-123456789abc/keys"
    with patch(
        "urllib.request.urlopen",
        side_effect=[
            io.BytesIO(b'{"api_key": "bootstrap-key", "expires": "2026-12-09T18:00:00Z"}'),
            io.BytesIO(b'{"authentication": {"external_user_id": false, "external_user_search": false}}'),
            io.BytesIO(b'{"guid": "12345678-1234-1234-1234-123456789abc"}'),
            _http_error(f"{server_url}/__api__/{key_path}", 403),
        ],
    ) as urlopen:
        try:
            main.get_api_key("c2VjcmV0", MagicMock(), server_url)
        except RuntimeError as e:
            assert f"HTTP 403 from {key_path}" in str(e)
            assert "Authentication.AdminsCanIssueAPIKeys" in str(e)
        else:
            raise AssertionError("Expected Connect to refuse the deployment key")

    assert urlopen.call_count == 4

CONNECT_402_PAGE = b"""<!DOCTYPE html>
<html>
  <head>
    <title>Error</title>
  </head>
  <body>
<h1>An error has occurred</h1>
<p id="message">License Expired</p>
<p id="detail">Your Posit Connect license has expired. Please contact sales@posit.co &amp; renew.</p>
  </body>
</html>
"""

ADVICE = "Your Posit Connect license may be expired or invalid. Please check your license file."


def test_post_bootstrap_402_is_a_license_error():
    bodies = [
        (
            CONNECT_402_PAGE,
            "Posit Connect refused the request because of its license: License Expired. "
            "Your Posit Connect license has expired. Please contact sales@posit.co & renew.",
        ),
        (
            b'<p id="message">Trial Expired</p>',
            f"Posit Connect refused the request because of its license: Trial Expired. {ADVICE}",
        ),
        (
            b"Launcher Feature Denied\n",
            f"Posit Connect refused the request because of its license: Launcher Feature Denied. {ADVICE}",
        ),
        (
            b"<html>unexpected</html>",
            f"Posit Connect refused the request because of its license: HTTP 402 Payment Required. {ADVICE}",
        ),
        (
            b"",
            f"Posit Connect refused the request because of its license: HTTP 402 Payment Required. {ADVICE}",
        ),
    ]
    for body, expected in bodies:
        with patch("urllib.request.urlopen", side_effect=_http_error("u", 402, body)):
            try:
                main.post_bootstrap("http://localhost:3939", "tok")
                assert False, "Expected LicenseError"
            except main.LicenseError as e:
                assert str(e) == expected


def test_get_api_key_reports_license_error_unwrapped():
    container = MagicMock()
    container.logs.return_value = b"some log\n"
    stderr = io.StringIO()
    error = _http_error("u", 402, CONNECT_402_PAGE)
    with patch("urllib.request.urlopen", side_effect=error), redirect_stderr(stderr):
        try:
            main.get_api_key("c2VjcmV0", container, "http://localhost:3939")
            assert False, "Expected LicenseError"
        except main.LicenseError as e:
            assert "Failed to bootstrap" not in str(e)
            assert "License Expired" in str(e)
    assert "some log" in stderr.getvalue()



def run_with_client(client, *args, port_free=True):
    """Run run() against a mock Docker client, expecting a RuntimeError."""
    with tempfile.NamedTemporaryFile(suffix=".lic") as license_file:
        argv = ["with-connect", "--license", license_file.name, "--quiet", *args]
        with (
            patch.object(sys, "argv", argv),
            patch.object(main.docker, "from_env", return_value=client),
            patch.object(main, "ensure_image"),
            patch.object(main, "is_port_free", return_value=port_free),
        ):
            try:
                main.run()
            except RuntimeError as e:
                return str(e)
    raise AssertionError("Expected RuntimeError")


def test_container_create_error_is_reported():
    errors = [
        docker.errors.APIError("400 Client Error: Bad Request (invalid mount config)"),
        requests.exceptions.ReadTimeout("Read timed out. (read timeout=60)"),
    ]
    for error in errors:
        client = MagicMock()
        client.containers.create.side_effect = error

        message = run_with_client(client)

        assert "Failed to create container from" in message
        assert str(error) in message


def test_container_start_error_removes_container():
    error = docker.errors.APIError("500 Server Error: OCI runtime create failed")
    client = MagicMock()
    container = client.containers.create.return_value
    container.start.side_effect = error

    message = run_with_client(client)

    assert "Failed to start container from" in message
    assert str(error) in message
    container.remove.assert_called_once_with(force=True)


def test_container_start_error_survives_failed_cleanup():
    client = MagicMock()
    container = client.containers.create.return_value
    container.start.side_effect = docker.errors.APIError("OCI runtime create failed")
    container.remove.side_effect = docker.errors.APIError("removal failed")

    message = run_with_client(client)

    assert "OCI runtime create failed" in message


def test_stop_error_is_reported():
    client = MagicMock()
    client.containers.get.return_value.stop.side_effect = docker.errors.APIError("permission denied")
    with (
        patch.object(sys, "argv", ["with-connect", "--stop", "abc123"]),
        patch.object(main.docker, "from_env", return_value=client),
    ):
        try:
            main.run()
            assert False, "Expected RuntimeError"
        except RuntimeError as e:
            assert "Failed to stop container abc123" in str(e)
            assert "permission denied" in str(e)


def test_cleanup_stop_error_does_not_hide_original_error():
    client = MagicMock()
    container = client.containers.create.return_value
    container.id = "abc123"
    container.logs.return_value = b""
    container.stop.side_effect = docker.errors.APIError("daemon went away")

    stderr = io.StringIO()
    with patch.object(main, "is_port_open", return_value=False), redirect_stderr(stderr):
        message = run_with_client(client)

    assert "did not start within 60 seconds" in message
    assert "Warning: failed to stop container abc123: daemon went away" in stderr.getvalue()

def run_until_port_wait(*args, port_free=True):
    """
    Run with a mock Docker client that publishes port 50000, stopping at
    the wait for Connect. Returns the client and what was printed to stderr.
    """
    client = MagicMock()
    container = client.containers.create.return_value
    container.ports = {"3939/tcp": [{"HostIp": "0.0.0.0", "HostPort": "50000"}]}
    container.logs.return_value = b""
    stderr = io.StringIO()
    with patch.object(main, "is_port_open", return_value=False), redirect_stderr(stderr):
        run_with_client(client, *args, port_free=port_free)
    return client, stderr.getvalue()


def test_default_port_used_when_free():
    client, stderr = run_until_port_wait()

    assert client.containers.create.call_args.kwargs["ports"] == {"3939/tcp": 3939}
    assert "Waiting for port 3939 to open" in stderr


def test_default_port_taken_uses_docker_assigned_port():
    client, stderr = run_until_port_wait(port_free=False)

    assert client.containers.create.call_args.kwargs["ports"] == {"3939/tcp": None}
    assert "Port 3939 is in use. Using port 50000." in stderr
    assert "Waiting for port 50000 to open" in stderr


def test_explicit_port_used_even_if_taken():
    client, stderr = run_until_port_wait("--port", "3939", port_free=False)

    assert client.containers.create.call_args.kwargs["ports"] == {"3939/tcp": 3939}
    assert "Waiting for port 3939 to open" in stderr


def run_until_http_server_wait(logs):
    """Run until the wait for the HTTP server times out; return the error."""
    client = MagicMock()
    container = client.containers.create.return_value
    container.logs.return_value = logs
    with (
        patch.object(main, "is_port_open", return_value=True),
        patch.object(main, "wait_for_http_server", return_value=False),
        redirect_stderr(io.StringIO()),
    ):
        return run_with_client(client)


def test_startup_timeout_mentions_license_warning():
    message = run_until_http_server_wait(
        b'level=warning msg="Unable to obtain a valid license: license file not found"\n'
    )

    assert message.startswith("Posit Connect did not log HTTP server start within 60 seconds.")
    assert 'Connect logged "Unable to obtain a valid license"' in message
    assert "Please check your license file." in message


def test_startup_timeout_without_license_warning():
    message = run_until_http_server_wait(b"Starting Posit Connect v2025.09.0\n")

    assert message == "Posit Connect did not log HTTP server start within 60 seconds."


def test_published_port_without_binding_is_an_error():
    container = MagicMock()
    container.ports = {}
    try:
        main.published_port(container)
        assert False, "Expected RuntimeError"
    except RuntimeError as e:
        assert "did not assign a host port" in str(e)

def test_docker_unreachable_is_reported():
    error = docker.errors.DockerException("Error while fetching server API version")
    with patch.object(main.docker, "from_env", side_effect=error):
        try:
            main.docker_client()
            assert False, "Expected RuntimeError"
        except RuntimeError as e:
            assert "Could not connect to Docker" in str(e)
            assert str(error) in str(e)


def write_docker_context(config_dir, name, host, current=True):
    """Write a Docker CLI context into a temp DOCKER_CONFIG directory."""
    if current:
        with open(os.path.join(config_dir, "config.json"), "w") as f:
            json.dump({"currentContext": name}, f)
    meta_dir = os.path.join(
        config_dir, "contexts", "meta", hashlib.sha256(name.encode()).hexdigest()
    )
    os.makedirs(meta_dir)
    meta = {"Name": name, "Metadata": {}, "Endpoints": {"docker": {"Host": host}}}
    with open(os.path.join(meta_dir, "meta.json"), "w") as f:
        json.dump(meta, f)


def docker_env(config_dir, **env):
    """Patch os.environ with only DOCKER_CONFIG and the given Docker variables."""
    base = {k: v for k, v in os.environ.items() if k not in ("DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG")}
    # docker-py falls back to ~/.docker/config.json, so keep HOME away from the real one
    return patch.dict(os.environ, {**base, "HOME": config_dir, "DOCKER_CONFIG": config_dir, **env}, clear=True)


def test_context_docker_host_uses_current_context():
    with tempfile.TemporaryDirectory() as config_dir:
        write_docker_context(config_dir, "desktop-linux", "unix:///Users/me/.docker/run/docker.sock")
        with docker_env(config_dir):
            assert main.context_docker_host() == "unix:///Users/me/.docker/run/docker.sock"


def test_context_docker_host_respects_docker_context():
    with tempfile.TemporaryDirectory() as config_dir:
        write_docker_context(config_dir, "desktop-linux", "unix:///desktop.sock")
        write_docker_context(config_dir, "colima", "unix:///colima.sock", current=False)
        with docker_env(config_dir, DOCKER_CONTEXT="colima"):
            assert main.context_docker_host() == "unix:///colima.sock"
        with docker_env(config_dir, DOCKER_CONTEXT="default"):
            assert main.context_docker_host() is None


def test_context_docker_host_defers_to_docker_host():
    with tempfile.TemporaryDirectory() as config_dir:
        write_docker_context(config_dir, "desktop-linux", "unix:///desktop.sock")
        with docker_env(config_dir, DOCKER_HOST="tcp://example.com:2376"):
            assert main.context_docker_host() is None


def test_context_docker_host_falls_back_to_default():
    hosts = ["unix:///var/run/docker.sock", "tcp://example.com:2376", "ssh://me@example.com"]
    for host in hosts:
        with tempfile.TemporaryDirectory() as config_dir:
            write_docker_context(config_dir, "other", host)
            with docker_env(config_dir):
                assert main.context_docker_host() is None, host
    # No config file, a missing context, and a corrupt context all use the default
    with tempfile.TemporaryDirectory() as config_dir:
        with docker_env(config_dir):
            assert main.context_docker_host() is None
        with open(os.path.join(config_dir, "config.json"), "w") as f:
            json.dump({"currentContext": "missing"}, f)
        with docker_env(config_dir):
            assert main.context_docker_host() is None
        meta_dir = os.path.join(config_dir, "contexts", "meta", hashlib.sha256(b"missing").hexdigest())
        os.makedirs(meta_dir)
        with open(os.path.join(meta_dir, "meta.json"), "w") as f:
            f.write("not json")
        with docker_env(config_dir):
            assert main.context_docker_host() is None


def test_docker_client_uses_context_host_and_timeout():
    docker_host = os.environ.get("DOCKER_HOST")
    with (
        patch.object(main, "context_docker_host", return_value="unix:///desktop.sock"),
        patch.object(main.docker, "from_env") as from_env,
    ):
        main.docker_client(timeout=300)
    assert from_env.call_args.kwargs["timeout"] == 300
    assert from_env.call_args.kwargs["environment"]["DOCKER_HOST"] == "unix:///desktop.sock"
    # The context host is passed to docker-py, not set in this process
    assert os.environ.get("DOCKER_HOST") == docker_host

    with (
        patch.object(main, "context_docker_host", return_value=None),
        patch.object(main.docker, "from_env") as from_env,
        patch.dict(os.environ, {"DOCKER_HOST": "tcp://example.com:2376"}),
    ):
        main.docker_client()
    assert from_env.call_args.kwargs["timeout"] == main.DOCKER_TIMEOUT
    assert from_env.call_args.kwargs["environment"]["DOCKER_HOST"] == "tcp://example.com:2376"

    # A context socket that isn't reachable is named in the error
    with (
        patch.object(main, "context_docker_host", return_value="unix:///desktop.sock"),
        patch.object(main.docker, "from_env", side_effect=docker.errors.DockerException("no socket")),
    ):
        try:
            main.docker_client()
            assert False, "Expected RuntimeError"
        except RuntimeError as e:
            assert "Could not connect to Docker at unix:///desktop.sock" in str(e)


def test_docker_timeout_option():
    with patch.dict(os.environ):
        os.environ.pop("DOCKER_CLIENT_TIMEOUT", None)
        assert parse_with_argv().docker_timeout == main.DOCKER_TIMEOUT
        assert parse_with_argv("--docker-timeout", "300").docker_timeout == 300
        assert parse_with_argv("--docker-timeout", "0.5").docker_timeout == 0.5

        os.environ["DOCKER_CLIENT_TIMEOUT"] = "240"
        assert parse_with_argv().docker_timeout == 240
        # The flag wins over the environment variable
        assert parse_with_argv("--docker-timeout", "30").docker_timeout == 30


def test_invalid_docker_timeout_is_rejected():
    with patch.dict(os.environ):
        os.environ.pop("DOCKER_CLIENT_TIMEOUT", None)
        for value in ("0", "-5", "inf", "nan"):
            code, output = parse_exit("--docker-timeout", value)
            assert code == 2
            assert f"{value} is not a valid timeout" in output
        code, output = parse_exit("--docker-timeout", "abc")
        assert code == 2
        assert "invalid timeout value: 'abc'" in output

        os.environ["DOCKER_CLIENT_TIMEOUT"] = "soon"
        code, output = parse_exit()
        assert code == 2
        assert "DOCKER_CLIENT_TIMEOUT: invalid timeout value: 'soon'" in output


def test_main_prints_short_error():
    output = io.StringIO()
    with patch.object(main, "run", side_effect=RuntimeError("boom")), redirect_stderr(output):
        try:
            main.main()
            assert False, "Expected SystemExit"
        except SystemExit as e:
            assert e.code == 1
    assert output.getvalue() == "Error: boom\n"


def test_installed_command_uses_main():
    with open(os.path.join(os.path.dirname(__file__), "pyproject.toml"), "rb") as f:
        scripts = tomllib.load(f)["project"]["scripts"]
    assert scripts["with-connect"] == "main:main"

if __name__ == "__main__":
    test_license_file_not_exists()
    print("✓ test_license_file_not_exists passed")

    test_config_file_not_exists()
    print("✓ test_config_file_not_exists passed")

    test_license_file_with_tilde_expansion()
    print("✓ test_license_file_with_tilde_expansion passed")

    test_license_warning_does_not_fail_startup()
    print("✓ test_license_warning_does_not_fail_startup passed")

    test_license_warning_waits_until_timeout()
    print("✓ test_license_warning_waits_until_timeout passed")

    test_valid_license_http_server_starts()
    print("✓ test_valid_license_http_server_starts passed")

    test_startup_logs_are_streamed_to_stderr()
    print("✓ test_startup_logs_are_streamed_to_stderr passed")

    test_startup_logs_quiet()
    print("✓ test_startup_logs_quiet passed")



    test_container_logs_dump_prints_only_unseen_lines()
    print("✓ test_container_logs_dump_prints_only_unseen_lines passed")

    test_container_logs_dump_prints_nothing_when_all_shown()
    print("✓ test_container_logs_dump_prints_nothing_when_all_shown passed")

    test_image_and_version_exclusive()
    print("✓ test_image_and_version_exclusive passed")

    test_image_without_tag()
    print("✓ test_image_without_tag passed")

    test_image_with_tag()
    print("✓ test_image_with_tag passed")

    test_get_docker_tag_latest()
    print("✓ test_get_docker_tag_latest passed")

    test_get_docker_tag_release()
    print("✓ test_get_docker_tag_release passed")

    test_get_docker_tag_preview()
    print("✓ test_get_docker_tag_preview passed")

    test_get_docker_tag_jammy_version()
    print("✓ test_get_docker_tag_jammy_version passed")

    test_get_docker_tag_bionic_version()
    print("✓ test_get_docker_tag_bionic_version passed")

    test_get_docker_tag_old_version()
    print("✓ test_get_docker_tag_old_version passed")

    test_get_docker_tag_invalid_format()
    print("✓ test_get_docker_tag_invalid_format passed")

    test_container_env_forces_service_log_to_stdout()
    print("✓ test_container_env_forces_service_log_to_stdout passed")

    test_container_env_allows_provisioning_confirmed_users()
    print("✓ test_container_env_allows_provisioning_confirmed_users passed")

    test_container_env_preserves_custom_confirmation_policy()
    print("✓ test_container_env_preserves_custom_confirmation_policy passed")

    test_container_env_user_vars_override_defaults()
    print("✓ test_container_env_user_vars_override_defaults passed")

    test_extract_server_version()
    print("✓ test_extract_server_version passed")

    test_extract_server_version_multiple_lines()
    print("✓ test_extract_server_version_multiple_lines passed")

    test_extract_server_version_not_found()
    print("✓ test_extract_server_version_not_found passed")

    test_extract_server_version_dev()
    print("✓ test_extract_server_version_dev passed")

    test_is_port_open_retries_until_port_opens()
    print("✓ test_is_port_open_retries_until_port_opens passed")

    test_is_port_open_times_out_on_closed_port()
    print("✓ test_is_port_open_times_out_on_closed_port passed")

    test_is_port_open_stops_when_container_exits()
    print("✓ test_is_port_open_stops_when_container_exits passed")

    test_local_image_usage()
    print("✓ test_local_image_usage passed")

    test_release_always_pulls()
    print("✓ test_release_always_pulls passed")

    test_preview_always_pulls()
    print("✓ test_preview_always_pulls passed")

    test_custom_port()
    print("✓ test_custom_port passed")

    test_stop_argument_in_help()
    print("✓ test_stop_argument_in_help passed")

    test_port_zero_is_rejected()
    print("✓ test_port_zero_is_rejected passed")

    test_port_above_range_is_rejected()
    print("✓ test_port_above_range_is_rejected passed")

    test_port_not_a_number_is_rejected()
    print("✓ test_port_not_a_number_is_rejected passed")

    test_port_range_limits_are_accepted()
    print("✓ test_port_range_limits_are_accepted passed")

    test_port_defaults_to_none()
    print("✓ test_port_defaults_to_none passed")

    test_is_port_free()
    print("✓ test_is_port_free passed")

    test_help_explains_how_to_stop()
    print("✓ test_help_explains_how_to_stop passed")

    test_command_after_separator()
    print("✓ test_command_after_separator passed")

    test_no_command_without_separator()
    print("✓ test_no_command_without_separator passed")

    test_separator_without_command_is_rejected()
    print("✓ test_separator_without_command_is_rejected passed")

    test_missing_command_fails_before_starting_connect()
    print("✓ test_missing_command_fails_before_starting_connect passed")

    test_check_command()
    print("✓ test_check_command passed")

    test_check_command_not_executable()
    print("✓ test_check_command_not_executable passed")

    test_check_command_empty_path_entry_searches_current_directory()
    print("✓ test_check_command_empty_path_entry_searches_current_directory passed")

    test_check_command_directory()
    print("✓ test_check_command_directory passed")

    test_stop_nonexistent_container()
    print("✓ test_stop_nonexistent_container passed")

    test_stop_connect_container_signals_connect()
    print("✓ test_stop_connect_container_signals_connect passed")

    test_stop_mode_signals_connect()
    print("✓ test_stop_mode_signals_connect passed")

    test_skip_bootstrap_start_only()
    print("✓ test_skip_bootstrap_start_only passed")

    test_skip_bootstrap_command()
    print("✓ test_skip_bootstrap_command passed")

    test_command_mode_signals_connect_after_command()
    print("✓ test_command_mode_signals_connect_after_command passed")

    test_stop_connect_container_falls_back_when_connect_not_signaled()
    print("✓ test_stop_connect_container_falls_back_when_connect_not_signaled passed")

    test_stop_connect_container_falls_back_on_errors()
    print("✓ test_stop_connect_container_falls_back_on_errors passed")

    test_make_bootstrap_jwt()
    print("✓ test_make_bootstrap_jwt passed")

    test_post_bootstrap_uses_v1()
    print("✓ test_post_bootstrap_uses_v1 passed")

    test_post_bootstrap_falls_back_to_experimental()
    print("✓ test_post_bootstrap_falls_back_to_experimental passed")

    test_post_bootstrap_raises_on_other_errors()
    print("✓ test_post_bootstrap_raises_on_other_errors passed")

    test_bootstrap_principal_provisions_deployment_key()
    print("✓ test_bootstrap_principal_provisions_deployment_key passed")

    test_bootstrap_principal_provisions_external_id_when_required()
    print("✓ test_bootstrap_principal_provisions_external_id_when_required passed")

    test_bootstrap_principal_rejects_external_user_search()
    print("✓ test_bootstrap_principal_rejects_external_user_search passed")

    test_bootstrap_principal_rejects_missing_authentication_capabilities()
    print("✓ test_bootstrap_principal_rejects_missing_authentication_capabilities passed")

    test_bootstrap_principal_explains_user_creation_failure()
    print("✓ test_bootstrap_principal_explains_user_creation_failure passed")

    test_legacy_bootstrap_returns_existing_user_key()
    print("✓ test_legacy_bootstrap_returns_existing_user_key passed")

    test_bootstrap_principal_fails_if_connect_refuses_the_deployment_key()
    print("✓ test_bootstrap_principal_fails_if_connect_refuses_the_deployment_key passed")
    test_post_bootstrap_402_is_a_license_error()
    print("✓ test_post_bootstrap_402_is_a_license_error passed")

    test_get_api_key_reports_license_error_unwrapped()
    print("✓ test_get_api_key_reports_license_error_unwrapped passed")

    test_container_create_error_is_reported()
    print("✓ test_container_create_error_is_reported passed")

    test_container_start_error_removes_container()
    print("✓ test_container_start_error_removes_container passed")

    test_container_start_error_survives_failed_cleanup()
    print("✓ test_container_start_error_survives_failed_cleanup passed")

    test_stop_error_is_reported()
    print("✓ test_stop_error_is_reported passed")

    test_cleanup_stop_error_does_not_hide_original_error()
    print("✓ test_cleanup_stop_error_does_not_hide_original_error passed")

    test_default_port_used_when_free()
    print("✓ test_default_port_used_when_free passed")

    test_default_port_taken_uses_docker_assigned_port()
    print("✓ test_default_port_taken_uses_docker_assigned_port passed")

    test_explicit_port_used_even_if_taken()
    print("✓ test_explicit_port_used_even_if_taken passed")

    test_startup_timeout_mentions_license_warning()
    print("✓ test_startup_timeout_mentions_license_warning passed")

    test_startup_timeout_without_license_warning()
    print("✓ test_startup_timeout_without_license_warning passed")

    test_published_port_without_binding_is_an_error()
    print("✓ test_published_port_without_binding_is_an_error passed")

    test_docker_unreachable_is_reported()
    print("✓ test_docker_unreachable_is_reported passed")

    test_context_docker_host_uses_current_context()
    print("✓ test_context_docker_host_uses_current_context passed")

    test_context_docker_host_respects_docker_context()
    print("✓ test_context_docker_host_respects_docker_context passed")

    test_context_docker_host_defers_to_docker_host()
    print("✓ test_context_docker_host_defers_to_docker_host passed")

    test_context_docker_host_falls_back_to_default()
    print("✓ test_context_docker_host_falls_back_to_default passed")

    test_docker_client_uses_context_host_and_timeout()
    print("✓ test_docker_client_uses_context_host_and_timeout passed")

    test_docker_timeout_option()
    print("✓ test_docker_timeout_option passed")

    test_invalid_docker_timeout_is_rejected()
    print("✓ test_invalid_docker_timeout_is_rejected passed")

    test_main_prints_short_error()
    print("✓ test_main_prints_short_error passed")

    test_installed_command_uses_main()
    print("✓ test_installed_command_uses_main passed")

    print("\nAll tests passed!")
