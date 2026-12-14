import os
import sys
import pytest
import subprocess


@pytest.fixture
def command_runner():
    """
    A pytest fixture to simplify running commands.  This is a helper
    function that you can use in multiple tests.
    """
    def _run_command(command_list, check=True):
        """
        Runs a command and returns the result.

        Args:
            command_list (list): A list of strings representing the command
                and its arguments (e.g., ["python", "my_script.py", "arg1"]).
            check (bool, optional):  If True, raise an exception if the
                command returns a non-zero exit code.  Defaults to True.

        Returns:
            subprocess.CompletedProcess: The result of the command.
        """
        return subprocess.run(
            command_list,
            capture_output=True,
            text=True,
            check=check,
        )
    return _run_command


@pytest.mark.skipif(
    sys.version_info >= (3, 15),
    reason="Python 3.15 is not yet fully supported by Nuitka.",
)
def test_nuitka_binary():
    """
    Tests the creation and execution of a Nuitka-compiled binary.
    """

    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    gather_licenses_script = os.path.join(repo_root, "scripts", "gather_licenses.py")

    subprocess.run(
        [sys.executable, gather_licenses_script],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=True,
    )

    nuitka_command = [
        sys.executable, "-m", "nuitka", "--onefile", "--assume-yes-for-downloads",
        "--include-data-file=./Whatsapp_Chat_Exporter/whatsapp.html=./Whatsapp_Chat_Exporter/whatsapp.html",
        "--include-data-files=THIRD-PARTY-NOTICES.txt=THIRD-PARTY-NOTICES.txt",
        "Whatsapp_Chat_Exporter",
        "--output-filename=wtsexporter.exe"  # use .exe on all platforms for compatibility
    ]

    compile_result = subprocess.run(
        nuitka_command,
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=True
    )
    print(f"Nuitka compilation output: {compile_result.stdout}")

    binary_path = os.path.join(repo_root, "wtsexporter.exe")
    assert os.path.exists(binary_path), f"Binary {binary_path} was not created."

    try:
        execute_result = subprocess.run(
            [binary_path, "--help"],
            capture_output=True,
            text=True,
            check=True,
        )
        print(f"Binary execution output: {execute_result.stdout}")
        assert "usage:" in execute_result.stdout.lower(), "Binary did not produce expected help output."

        licenses_result = subprocess.run(
            [binary_path, "--licenses"],
            capture_output=True,
            text=True,
            check=True,
        )
        assert "THIRD-PARTY SOFTWARE NOTICES" in licenses_result.stdout, (
            "Binary did not print the bundled third-party licenses."
        )
        assert "bplist-python" in licenses_result.stdout, (
            "Binary did not print the vendored bplist-python license."
        )
        assert "LicenseReport.rst.j2" not in licenses_result.stdout, (
            "Binary printed a nested Nuitka source template instead of a license notice."
        )
        assert "nuitka/build/inline_copy/" not in licenses_result.stdout, (
            "Binary printed nested vendored Nuitka source licenses."
        )
    except subprocess.CalledProcessError as e:
        print(f"Binary execution failed with error: {e.stderr}")
        raise
    finally:
        for artifact in (binary_path, os.path.join(repo_root, "THIRD-PARTY-NOTICES.txt")):
            if os.path.exists(artifact):
                os.remove(artifact)
