from pathlib import Path
import tempfile

print("Testing writable sandbox...")

# Write a file inside the container's workspace
Path("/workspace/generated.txt").write_text(
    "This file was generated inside Docker!"
)

print("Workspace write: SUCCESS")

# Write a temporary file
temp_path = Path(tempfile.gettempdir()) / "codesage_test.txt"
temp_path.write_text("Temporary test data")

print("Temporary write: SUCCESS")
print("All tests finished!")