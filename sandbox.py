
import os
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path

# ============================================================
# 1. CONFIGURATION
# ============================================================

PROJECT_ROOT = Path(__file__).resolve().parent
WORKSPACE_ROOT = (PROJECT_ROOT / "workspace").resolve()
RUNS_ROOT = PROJECT_ROOT / ".sandbox_runs"

DOCKER_IMAGE = "python:3.12-slim"
TIMEOUT_SECONDS = 30

# Workspace limits
MAX_FILES = 500
MAX_TOTAL_BYTES = 20 * 1024 * 1024  # 20 MiB
MAX_FILE_BYTES = 2 * 1024 * 1024    # 2 MiB


# ============================================================
# 2. WORKSPACE VALIDATION
# ============================================================

def validate_workspace():
    """
    Check that the workspace contains only supported files
    and does not exceed the configured limits.
    """

    if not WORKSPACE_ROOT.is_dir():
        raise ValueError("Workspace directory not found.")

    file_count = 0
    total_bytes = 0

    for root, directories, files in os.walk(
        WORKSPACE_ROOT,
        followlinks=False
    ):
        for name in directories + files:
            path = Path(root) / name

            # Reject symbolic links and Windows junctions.
            if path.is_symlink() or (
                hasattr(path, "is_junction")
                and path.is_junction()
            ):
                raise ValueError(
                    f"Linked paths are not allowed: {path}"
                )

            if path.is_file():
                file_count += 1
                size = path.stat().st_size
                total_bytes += size

                if size > MAX_FILE_BYTES:
                    raise ValueError(
                        f"File exceeds size limit: {path.name}"
                    )

            elif not path.is_dir():
                raise ValueError(
                    f"Unsupported filesystem entry: {path}"
                )

            if file_count > MAX_FILES:
                raise ValueError("Too many workspace files.")

            if total_bytes > MAX_TOTAL_BYTES:
                raise ValueError("Workspace is too large.")


# ============================================================
# 3. CONTAINER CLEANUP
# ============================================================

def container_is_gone(name: str) -> bool:
    """
    Check whether Docker has any container with this exact name.

    Returns True only when Docker responds successfully
    and no matching container exists.
    """

    try:
        result = subprocess.run(
            [
                "docker", "ps", "-a",
                "--filter", f"name=^/{name}$",
                "--format", "{{.Names}}",
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )

        return (
            result.returncode == 0
            and result.stdout.strip() == ""
        )

    except (OSError, subprocess.TimeoutExpired):
        return False


def remove_container(name: str) -> bool:
    """
    Remove the named container if it still exists.

    Docker's --rm flag may have already removed it,
    so check first before attempting forced removal.
    """

    if container_is_gone(name):
        return True

    try:
        subprocess.run(
            ["docker", "rm", "-f", name],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )

    except (OSError, subprocess.TimeoutExpired):
        return False

    return container_is_gone(name)


# ============================================================
# 4. SANDBOX EXECUTION
# ============================================================

def run_python_sandbox(filename: str) -> dict:
    """
    Execute a Python file inside a restricted Docker container.

    Workflow:
        1. Validate workspace and filename.
        2. Create a disposable copy of the workspace.
        3. Run the Python file inside Docker.
        4. Capture stdout, stderr, and exit code.
        5. Remove the container and temporary files.

    The original workspace is not mounted into Docker.
    """

    # --------------------------------------------------------
    # STEP 1: VALIDATE WORKSPACE AND FILE
    # --------------------------------------------------------

    try:
        validate_workspace()

        target = (WORKSPACE_ROOT / filename).resolve()

        if not target.is_relative_to(WORKSPACE_ROOT):
            raise ValueError("Path escapes the workspace.")

        if not target.is_file():
            raise ValueError("Python file not found.")

        if target.suffix != ".py":
            raise ValueError("Only Python files are supported.")

        relative_path = target.relative_to(WORKSPACE_ROOT)

    except (ValueError, OSError) as exc:
        return {"error": str(exc)}

    # --------------------------------------------------------
    # STEP 2: CREATE A DISPOSABLE WORKSPACE COPY
    # --------------------------------------------------------

    RUNS_ROOT.mkdir(parents=True, exist_ok=True)

    scratch_root = Path(
        tempfile.mkdtemp(
            prefix="run_",
            dir=RUNS_ROOT,
        )
    )

    scratch = scratch_root / "project"

    try:
        shutil.copytree(
            WORKSPACE_ROOT,
            scratch,
        )

    except (OSError, shutil.Error) as exc:
        shutil.rmtree(
            scratch_root,
            ignore_errors=True,
        )

        return {
            "error": f"Workspace copy failed: {exc}"
        }

    # --------------------------------------------------------
    # STEP 3: BUILD THE DOCKER COMMAND
    # --------------------------------------------------------

    container_name = "codesage-" + uuid.uuid4().hex[:12]

    container_path = (
        "/workspace/" + relative_path.as_posix()
    )

    command = [
        "docker",
        "run",
        "--rm",

        # Unique container name for cleanup
        "--name",
        container_name,

        # Use locally downloaded Python image
        "--pull",
        "never",

        # Disable external networking
        "--network",
        "none",

        # Resource limits
        "--memory",
        "256m",
        "--cpus",
        "0.5",
        "--pids-limit",
        "64",

        # Filesystem and privilege restrictions
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",

        # Run as an unprivileged Linux user
        "--user",
        "65534:65534",

        # Mount disposable project copy
        "--mount",
        (
            f"type=bind,source={scratch},"
            "target=/workspace"
        ),

        # Allow limited temporary storage
        "--tmpfs",
        "/tmp:rw,nosuid,noexec,size=32m",

        # Set working directory inside container
        "--workdir",
        "/workspace",

        # Docker image
        DOCKER_IMAGE,

        # Command executed inside container
        "python",
        "-B",
        container_path,
    ]

    # --------------------------------------------------------
    # STEP 4: EXECUTE DOCKER
    # --------------------------------------------------------

    result_data = {}

    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=TIMEOUT_SECONDS,
            check=False,
        )

        result_data = {
            "returncode": result.returncode,
            "stdout": result.stdout[:4000],
            "stderr": result.stderr[:2000],
        }

    except subprocess.TimeoutExpired:
        result_data = {
            "error": "Execution timed out."
        }

    except OSError as exc:
        result_data = {
            "error": f"Docker execution failed: {exc}"
        }

    # --------------------------------------------------------
    # STEP 5: CLEANUP
    # --------------------------------------------------------

    finally:
        removed = remove_container(container_name)

        if removed:
            try:
                shutil.rmtree(scratch_root)

            except OSError as exc:
                result_data["cleanup_warning"] = (
                    f"Could not remove temporary files: {exc}"
                )

        else:
            # Preserve scratch files if container removal
            # cannot be confirmed.
            result_data["cleanup_warning"] = (
                "Could not confirm container cleanup."
            )

            result_data["scratch_directory"] = str(
                scratch_root
            )

    return result_data


def run_tests_sandbox(directory: str = ".") -> dict:
    """
    Discover and run unittest tests inside the same restricted container
    used by run_python_sandbox. Uses the standard-library unittest runner
    (the slim image has no pytest and the container has no network).

    The Docker flags below mirror run_python_sandbox intentionally so both
    execution paths share identical isolation guarantees.
    """

    # STEP 1: VALIDATE WORKSPACE AND DIRECTORY
    try:
        validate_workspace()

        target = (WORKSPACE_ROOT / directory).resolve()

        if not target.is_relative_to(WORKSPACE_ROOT):
            raise ValueError("Path escapes the workspace.")

        if not target.is_dir():
            raise ValueError("Test directory not found.")

        relative_path = target.relative_to(WORKSPACE_ROOT)

    except (ValueError, OSError) as exc:
        return {"error": str(exc)}

    # STEP 2: CREATE A DISPOSABLE WORKSPACE COPY
    RUNS_ROOT.mkdir(parents=True, exist_ok=True)

    scratch_root = Path(tempfile.mkdtemp(prefix="run_", dir=RUNS_ROOT))
    scratch = scratch_root / "project"

    try:
        shutil.copytree(WORKSPACE_ROOT, scratch)
    except (OSError, shutil.Error) as exc:
        shutil.rmtree(scratch_root, ignore_errors=True)
        return {"error": f"Workspace copy failed: {exc}"}

    # STEP 3: BUILD THE DOCKER COMMAND
    container_name = "codesage-" + uuid.uuid4().hex[:12]
    start_dir = "/workspace/" + relative_path.as_posix()

    command = [
        "docker", "run", "--rm",
        "--name", container_name,
        "--pull", "never",
        "--network", "none",
        "--memory", "256m",
        "--cpus", "0.5",
        "--pids-limit", "64",
        "--read-only",
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--user", "65534:65534",
        "--mount", f"type=bind,source={scratch},target=/workspace",
        "--tmpfs", "/tmp:rw,nosuid,noexec,size=32m",
        "--workdir", "/workspace",
        DOCKER_IMAGE,
        "python", "-m", "unittest", "discover", "-v", "-s", start_dir,
    ]

    # STEP 4: EXECUTE DOCKER
    result_data = {}
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=TIMEOUT_SECONDS,
            check=False,
        )
        result_data = {
            "returncode": result.returncode,
            "passed": result.returncode == 0,
            "stdout": result.stdout[:4000],
            "stderr": result.stderr[:2000],
        }
    except subprocess.TimeoutExpired:
        result_data = {"error": "Execution timed out."}
    except OSError as exc:
        result_data = {"error": f"Docker execution failed: {exc}"}

    # STEP 5: CLEANUP
    finally:
        removed = remove_container(container_name)
        if removed:
            try:
                shutil.rmtree(scratch_root)
            except OSError as exc:
                result_data["cleanup_warning"] = (
                    f"Could not remove temporary files: {exc}"
                )
        else:
            result_data["cleanup_warning"] = (
                "Could not confirm container cleanup."
            )
            result_data["scratch_directory"] = str(scratch_root)

    return result_data


# ============================================================
# 5. STANDALONE TEST
# ============================================================

if __name__ == "__main__":
    print(run_python_sandbox("test_writes.py"))
