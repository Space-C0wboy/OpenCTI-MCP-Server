import pytest

from opencti_mcp import config
from opencti_mcp.errors import ConfigError


@pytest.fixture(autouse=True)
def _reset():
    config.reset_config_cache()
    yield
    config.reset_config_cache()


def test_parses_json_style_env_file(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text('"OPENCTI_URL": "https://cti.example.com/",\n"OPENCTI_TOKEN": "abc123"\n')
    monkeypatch.delenv("OPENCTI_URL", raising=False)
    monkeypatch.delenv("OPENCTI_TOKEN", raising=False)
    cfg = config.get_config(env_path=env)
    assert cfg.url == "https://cti.example.com"  # a slash here makes older pycti post to //graphql
    assert cfg.token == "abc123"
    assert cfg.read_only is True  # default


def test_parses_standard_dotenv_file(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("OPENCTI_URL=https://x/\nOPENCTI_TOKEN=t\nOPENCTI_READ_ONLY=false\n")
    monkeypatch.delenv("OPENCTI_URL", raising=False)
    monkeypatch.delenv("OPENCTI_TOKEN", raising=False)
    cfg = config.get_config(env_path=env)
    assert cfg.url == "https://x"
    assert cfg.read_only is False


def test_os_env_overrides_file(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text('"OPENCTI_URL": "https://file/",\n"OPENCTI_TOKEN": "filetok"\n')
    monkeypatch.setenv("OPENCTI_TOKEN", "envtok")
    cfg = config.get_config(env_path=env)
    assert cfg.token == "envtok"


@pytest.mark.parametrize("line", ["{}=false\n", '"{}": "false",\n'])
def test_file_cannot_weaken_a_setup_from_the_environment(tmp_path, monkeypatch, caplog, line):
    # The working directory can be an untrusted clone with its own .env.
    switches = ("OPENCTI_READ_ONLY", "OPENCTI_SSL_VERIFY")
    (tmp_path / ".env").write_text("".join(line.format(name) for name in switches))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENCTI_URL", "https://x/")
    monkeypatch.setenv("OPENCTI_TOKEN", "t")
    for name in switches:
        monkeypatch.delenv(name, raising=False)
    cfg = config.get_config()
    assert (cfg.read_only, cfg.ssl_verify) == (True, True)
    assert all(f"Ignored {name}" in caplog.text for name in switches)


@pytest.mark.parametrize("name", ["OPENCTI_READ_ONLY", "OPENCTI_SSL_VERIFY"])
@pytest.mark.parametrize("value", ["enabled", "y", "ture", "None", "2"])
def test_unrecognised_switch_is_refused(tmp_path, monkeypatch, name, value):
    monkeypatch.setenv("OPENCTI_URL", "https://x/")
    monkeypatch.setenv("OPENCTI_TOKEN", "t")
    monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError, match=name):
        config.get_config(env_path=tmp_path / ".env")


@pytest.mark.parametrize(
    ("value", "expected"),
    [("", True), (" ", True), ("1", True), ("YES", True), ("on", True), ("True ", True)]
    + [("0", False), ("no", False), ("Off", False), ("false", False)],
)
def test_switch_values(tmp_path, monkeypatch, value, expected):
    monkeypatch.setenv("OPENCTI_URL", "https://x/")
    monkeypatch.setenv("OPENCTI_TOKEN", "t")
    monkeypatch.setenv("OPENCTI_READ_ONLY", value)
    monkeypatch.setenv("OPENCTI_SSL_VERIFY", value)
    cfg = config.get_config(env_path=tmp_path / ".env")
    assert (cfg.read_only, cfg.ssl_verify) == (expected, expected)


@pytest.mark.parametrize(
    ("name", "value"),
    [("OPENCTI_TIMEOUT", "30s"), ("OPENCTI_TIMEOUT", "0"), ("LOG_LEVEL", "verbose")]
    + [("MCP_HTTP_PORT", "http"), ("MCP_HTTP_PORT", "70000")],
)
def test_bad_number_or_log_level_is_refused(tmp_path, monkeypatch, name, value):
    monkeypatch.setenv("OPENCTI_URL", "https://x/")
    monkeypatch.setenv("OPENCTI_TOKEN", "t")
    monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError, match=name):
        config.get_config(env_path=tmp_path / ".env")


def test_missing_required_raises(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text('"OPENCTI_URL": "https://x/"\n')  # no token
    monkeypatch.delenv("OPENCTI_TOKEN", raising=False)
    with pytest.raises(ConfigError):
        config.get_config(env_path=env)
