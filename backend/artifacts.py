"""Filesystem layout shared by producers, direct agent calls and job expiry."""
import os


OUTPUT_DIR = os.path.join(os.path.dirname(__file__), "output")


def job_directory(root: str, job_id: str) -> str:
    return os.path.join(root, f"job_{job_id}")


def prepare_output(directory: str | None = None) -> str:
    directory = directory or OUTPUT_DIR
    os.makedirs(directory, exist_ok=True)
    return directory


def reserve_job_directory(root: str, job_id: str) -> str | None:
    """Claim a new directory. An existing file or directory belongs to another job."""
    prepare_output(root)
    directory = job_directory(root, job_id)
    try:
        os.mkdir(directory)
    except FileExistsError:
        return None
    return directory
