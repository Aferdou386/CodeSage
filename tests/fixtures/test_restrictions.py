from pathlib import Path
import errno

print("Checking filesystem permissions...")

try:
    Path("/workspace/unauthorized.txt").write_text("test")
    print("WRITE SUCCEEDED — restriction failed!")

except OSError as e:
    if e.errno == errno.EROFS:
        print("WRITE BLOCKED — read-only filesystem enforced!")
    else:
        raise