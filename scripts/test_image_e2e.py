import json, urllib.request, urllib.error, re, sys
sys.path.insert(0, r"D:\fin-kb")
BASE = "http://127.0.0.1:8000"

def call(method, path, body=None, token=None):
    h = {}; data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8"); h["Content-Type"] = "application/json"
    if token:
        h["Authorization"] = "Bearer " + token
    req = urllib.request.Request(BASE + path, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            return r.status, r.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")

def parse_sse(text):
    events = []; ev = ""; data = []
    for line in text.splitlines():
        if line.startswith("event:"): ev = line[6:].strip()
        elif line.startswith("data:"): data.append(line[5:].strip())
        elif line.strip() == "" and (ev or data):
            events.append((ev, json.loads("\n".join(data)))); ev = ""; data = []
    return events

st, body = call("POST", "/api/auth/register", {"username": "imgcheck", "password": "secret123"})
if st != 200:
    st, body = call("POST", "/api/auth/login", {"username": "imgcheck", "password": "secret123"})
token = json.loads(body)["token"]

q = "深交所主板投资入市手册里关于主板交易有哪些主要内容？"
st, body = call("POST", "/api/chat/stream", {"question": q}, token=token)
evs = parse_sse(body)
done = [e[1] for e in evs if e[0] == "done"][0]
cites = [e[1] for e in evs if e[0] == "citations"][0]["citations"]
ans = done["answer"]
print("answer:", ans[:400].replace("\n", " "))
print("---")
print("image markdown in answer:", bool(re.search(r"!\[[^\]]*\]\(http[^)]+\)", ans)))
print("image url in answer:", bool(re.search(r"http://192\.168\.10\.170:9000/[^\s)\]]+", ans)))
urls = re.findall(r"http://192\.168\.10\.170:9000/[^\s)\]]+", ans)
if urls:
    with urllib.request.urlopen(urls[0], timeout=15) as r:
        print("image fetch:", r.status, r.headers.get("Content-Type"), len(r.read()), "bytes")
print("citations:", len(cites))
for c in cites[:3]:
    print("  ", c["index"], c["doc_type"], c["title"], "p", c["page"], "| has img:", "![图片](" in (c.get("snippet") or ""))
call("DELETE", f"/api/conversations/{done['conversation_id']}", token=token)

from backend.app import db
db.users().delete_many({"username": "imgcheck"}); db.sessions().delete_many({})
print("IMG E2E DONE")
