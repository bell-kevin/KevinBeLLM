import sys
sys.path.insert(0, sys.argv[1])
import uvicorn
import app.tools
app.tools.USER_AGENT = "assistant-tools/2.0 (+https://example.org/contact)"
from app.main import app as service
uvicorn.run(service, host="127.0.0.1", port=3000, access_log=False)
