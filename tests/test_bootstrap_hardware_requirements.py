import importlib.util
import subprocess
from pathlib import Path
from unittest.mock import call, patch

import pytest

SPEC = importlib.util.spec_from_file_location(
    "bootstrap_models", Path(__file__).resolve().parents[1] / "scripts" / "bootstrap_models.py"
)
bootstrap = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(bootstrap)


def test_flash_attention_is_kept_on_ampere_and_newer(tmp_path: Path):
    requirements = tmp_path / "requirements.txt"
    requirements.write_text("torch\nflash-attn; sys_platform == 'linux'\nnumpy\n", encoding="utf-8")

    with patch.object(bootstrap, "_cuda_compute_capability", return_value=(8, 0)):
        filtered = bootstrap._requirements_for_local_hardware(requirements)
    if bootstrap.is_windows():
        # flash-attn has no Windows wheels; ACE-Step uses SDPA/eager there even on Ampere+.
        assert "flash-attn" not in filtered.read_text(encoding="utf-8")
    else:
        assert filtered == requirements


def test_flash_attention_is_removed_on_turing(tmp_path: Path):
    requirements = tmp_path / "requirements.txt"
    requirements.write_text("torch\nflash-attn; sys_platform == 'linux'\nnumpy\n", encoding="utf-8")

    with patch.object(bootstrap, "_cuda_compute_capability", return_value=(7, 5)):
        filtered = bootstrap._requirements_for_local_hardware(requirements)

    assert filtered != requirements
    assert "flash-attn" not in filtered.read_text(encoding="utf-8")
    assert "numpy" in filtered.read_text(encoding="utf-8")


def test_nltk_g2p_data_downloads_only_when_missing():
    with patch("nltk.data.find", side_effect=LookupError("missing")), patch("nltk.download", return_value=True) as download:
        bootstrap.ensure_nltk_g2p_data()
    download.assert_has_calls([
        call("averaged_perceptron_tagger_eng", quiet=True),
        call("averaged_perceptron_tagger", quiet=True),
        call("cmudict", quiet=True),
    ])
    assert download.call_count == 3


def test_nltk_g2p_data_noop_when_present():
    with patch("nltk.data.find", return_value="/tmp/tagger"), patch("nltk.download") as download:
        bootstrap.ensure_nltk_g2p_data()
    download.assert_not_called()


def test_no_flash_requirements_use_platform_tempdir(tmp_path: Path):
    requirements = tmp_path / "requirements.txt"
    requirements.write_text("torch\nflash-attn\n", encoding="utf-8")
    platform_temp = tmp_path / "platform-temp"
    platform_temp.mkdir()

    with patch.object(bootstrap, "_cuda_compute_capability", return_value=(7, 5)), patch.object(bootstrap.tempfile, "gettempdir", return_value=str(platform_temp)):
        filtered = bootstrap._requirements_for_local_hardware(requirements)

    assert filtered.parent == platform_temp
    assert filtered.exists()


def test_clone_or_update_skips_pull_when_downstream_patches_are_present(tmp_path: Path):
    from unittest.mock import Mock

    from bdf_studio.engines.downloader import clone_or_update

    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return Mock(stdout=" M patched.py\n")

    with patch("bdf_studio.engines.downloader.subprocess.run", side_effect=fake_run):
        assert clone_or_update("https://example.invalid/repo.git", repo) == repo

    assert calls == [["git", "-C", str(repo), "status", "--porcelain"]]


def test_clone_or_update_pulls_clean_existing_repo(tmp_path: Path):
    from unittest.mock import Mock

    from bdf_studio.engines.downloader import clone_or_update

    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return Mock(stdout="")

    with patch("bdf_studio.engines.downloader.subprocess.run", side_effect=fake_run):
        assert clone_or_update("https://example.invalid/repo.git", repo) == repo

    assert calls == [
        ["git", "-C", str(repo), "status", "--porcelain"],
        ["git", "-C", str(repo), "pull", "--ff-only"],
    ]

def test_torch_pins_stripped_and_numpy_relaxed_on_windows_py313(tmp_path: Path):
    import sys

    requirements = tmp_path / "requirements.txt"
    requirements.write_text(
        "torch==2.2.0\ntorchaudio==2.2.0\nnumpy<2.0.0\nlibrosa==0.11.0\n",
        encoding="utf-8",
    )
    with patch.object(bootstrap, "_cuda_compute_capability", return_value=(7, 5)):
        filtered = bootstrap._requirements_for_local_hardware(requirements)
    text = filtered.read_text(encoding="utf-8")
    if bootstrap.is_windows():
        assert "torch==2.2.0" not in text
        assert "torchaudio==2.2.0" not in text
    if sys.version_info >= (3, 13):
        assert "numpy<2.0.0" not in text
        assert "numpy" in text
    assert "librosa==0.11.0" in text


def test_torch_pins_stripped_on_linux_when_numpy2_abi_is_present(tmp_path: Path):
    requirements = tmp_path / "requirements.txt"
    requirements.write_text(
        "torch==2.2.0\ntorchaudio==2.2.0\ntorchcodec==0.10.0\ntorchvision==0.17.0\nnumpy<2.0.0\n",
        encoding="utf-8",
    )

    with patch.object(bootstrap, "is_windows", return_value=False), patch.object(
        bootstrap, "_cuda_compute_capability", return_value=(7, 5)
    ), patch.object(bootstrap, "_installed_numpy_major", return_value=2):
        filtered = bootstrap._requirements_for_local_hardware(requirements)

    text = filtered.read_text(encoding="utf-8")
    assert "torch==2.2.0" not in text
    assert "torchaudio==2.2.0" not in text
    assert "torchcodec==0.10.0" not in text
    assert "torchcodec\n" in text
    assert "torchvision==0.17.0" in text
    assert "numpy>=2.0,<2.6" in text


def test_windows_msvc_env_sets_distutils_use_sdk_when_toolchain_present():
    env = bootstrap._windows_msvc_env()
    if bootstrap.is_windows():
        # MSVC Build Tools are installed on the verification host; elsewhere None is fine.
        if env is not None:
            assert env.get("DISTUTILS_USE_SDK") == "1"
            assert any(k.upper() == "INCLUDE" for k in env)
    else:
        assert env is None


def test_windows_prebuilt_wheel_substitutions_and_marker_preservation(tmp_path: Path):
    requirements = tmp_path / "requirements.txt"
    requirements.write_text(
        "webrtcvad==2.0.10; sys_platform == 'win32'\n"
        "pyworld>=0.3.4 # comment\n"
        "editdistance==0.8.1\n"
        "webrtcvad-wheels==2.0.14\n"
        "numpy>=1.24\n",
        encoding="utf-8",
    )
    with patch.object(bootstrap, "is_windows", return_value=True), patch.object(
        bootstrap, "_cuda_compute_capability", return_value=(8, 0)
    ):
        filtered = bootstrap._requirements_for_local_hardware(requirements)

    text = filtered.read_text(encoding="utf-8")
    assert "webrtcvad-wheels; sys_platform == 'win32'" in text
    assert "pyworld-prebuilt # comment" in text
    assert "editdistance\n" in text
    assert "editdistance==0.8.1" not in text
    assert "webrtcvad-wheels==2.0.14" in text
    assert "numpy>=1.24" in text


def test_pip_install_packages_preserves_mirror_and_package_order():
    with patch.object(bootstrap, "run") as run, patch.object(
        bootstrap, "_windows_msvc_env", return_value=None
    ):
        bootstrap.pip_install_packages(
            ["diskcache", "pytorch-wavelets>=1.3.0"], "https://mirror.invalid/simple"
        )

    cmd = run.call_args.args[0]
    assert cmd[1:4] == ["-m", "pip", "install"]
    assert "diskcache" in cmd
    assert "pytorch-wavelets>=1.3.0" in cmd
    assert cmd[-2:] == ["-i", "https://mirror.invalid/simple"]


def test_pip_install_prints_msvc_winget_hint_on_windows_failure_without_msvc(tmp_path: Path, capsys):
    import subprocess

    requirements = tmp_path / "requirements.txt"
    requirements.write_text("numpy\n", encoding="utf-8")

    err = subprocess.CalledProcessError(1, ["pip", "install"])
    with patch.object(bootstrap, "is_windows", return_value=True), patch.object(
        bootstrap, "_cuda_compute_capability", return_value=(7, 5)
    ), patch.object(bootstrap, "_windows_msvc_env", return_value=None), patch.object(
        bootstrap, "run", side_effect=err
    ):
        try:
            bootstrap.pip_install(requirements)
        except subprocess.CalledProcessError:
            pass
        else:
            raise AssertionError("expected CalledProcessError to be re-raised")

    out = capsys.readouterr().out
    assert "winget install Microsoft.VisualStudio.2022.BuildTools" in out


def test_clone_or_update_removes_the_partial_checkout_after_a_clone_timeout(tmp_path: Path):
    from bdf_studio.engines import downloader

    destination = tmp_path / "repo"

    def _killed_clone(cmd, **kwargs):
        assert kwargs["timeout"] == downloader._GIT_CLONE_TIMEOUT_S
        pack = destination / ".git" / "objects" / "pack"
        pack.mkdir(parents=True)
        partial = pack / "tmp_pack"
        partial.write_bytes(b"partial")
        partial.chmod(0o444)
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    with patch.object(downloader, "find_git", return_value="git"), patch.object(
        downloader.subprocess, "run", side_effect=_killed_clone
    ):
        with pytest.raises(subprocess.TimeoutExpired):
            downloader.clone_or_update("https://example.invalid/repo.git", destination)

    assert not destination.exists()
