import sys
sys.path.insert(0, sys.argv[1])
import uvicorn
import app.main as service
service.USER_AGENT = "assistant-tools/2.0 (+https://example.org/contact)"
uvicorn.run(service.app, host="127.0.0.1", port=8090, log_level="warning")
