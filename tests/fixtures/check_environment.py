import os
import platform
from pathlib import Path

print("Operating system:", platform.system())
print("Current directory:", os.getcwd())
print("Container workspace exists:", Path("/workspace").exists())
print("Windows L: drive exists:", Path("L:/").exists())