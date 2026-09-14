import subprocess

import pytest

from tail_stress.auth import AuthError, EnvProvider, GcloudProvider, NoneProvider, Token


def _proc(stdout="", returncode=0, stderr=""):
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


def _runner(result):
    def run(argv):
        if result is Exception:
            raise FileNotFoundError("gcloud")
        return result
    return run


def test_none_provider_yields_no_token():
    assert NoneProvider().token() is None


def test_env_provider_reads_the_variable():
    token = EnvProvider("MY_KEY", env={"MY_KEY": "abc"}).token()
    assert token.value == "abc"
    # A static key has no discoverable expiry, so it must not be given an
    # invented deadline the budget check would then enforce.
    assert token.remaining_s() == float("inf")


def test_env_provider_errors_when_unset():
    with pytest.raises(AuthError, match="MY_KEY"):
        EnvProvider("MY_KEY", env={}).token()


def test_gcloud_success_with_assumed_expiry():
    p = GcloudProvider(probe_expiry=False, assumed_ttl_s=3300, runner=_runner(_proc("tok\n")))
    token = p.token()
    assert token.value == "tok"
    assert token.expiry_source == "assumed"
    assert 3200 < token.remaining_s() <= 3300


def test_gcloud_missing_binary_names_the_remedy():
    p = GcloudProvider(runner=_runner(Exception))
    with pytest.raises(AuthError, match="Install the Google Cloud SDK"):
        p.token()


def test_gcloud_nonzero_exit_surfaces_stderr():
    p = GcloudProvider(runner=_runner(_proc(returncode=1, stderr="no creds")))
    with pytest.raises(AuthError, match="gcloud auth login"):
        p.token()


def test_gcloud_empty_output_is_an_error():
    p = GcloudProvider(runner=_runner(_proc("  \n")))
    with pytest.raises(AuthError, match="empty token"):
        p.token()


def test_token_is_cached_until_the_margin():
    calls = []

    def run(argv):
        calls.append(argv)
        return _proc("tok\n")

    p = GcloudProvider(probe_expiry=False, runner=run)
    p.token()
    p.token()
    assert len(calls) == 1
    p.token(force_refresh=True)
    assert len(calls) == 2


def test_probe_failure_falls_back_to_assumed():
    def bad_urlopen(url):
        raise OSError("no network")

    p = GcloudProvider(probe_expiry=True, runner=_runner(_proc("tok\n")), urlopen=bad_urlopen)
    assert p.token().expiry_source == "assumed"


def test_describe_never_includes_the_token():
    token = Token("secret-value", None, "gcloud", "assumed")
    assert "secret-value" not in str(token.describe())
