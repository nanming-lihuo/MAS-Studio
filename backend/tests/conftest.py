import os
import tempfile

os.environ["MAS_DATA_DIR"] = tempfile.mkdtemp(prefix="mas-test-session-")
os.environ["MAS_DISABLE_WORKER"] = "1"
