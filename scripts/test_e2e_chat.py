import json, urllib.request, urllib.error, uuid, sys
sys.path.insert(0, r"D:\fin-kb")

BASE = "http://127.0.0.1:8000"

def call(method, path, body=None, token=None):
    headers = {}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8"); headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")

def parse_sse(text):
    events = []
    ev = ""
    data = []
    for line in text.splitlines():
        if line.startswith("event:"):
            ev = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].strip())
        elif line.strip() == "" and (ev or data):
            try:
                events.append((ev, json.loads("\n".join(data))))
            except Exception:
                events.append((ev, "\n".join(data)))
            ev = ""; data = []
    return events

# register/login
st, body = call("POST", "/api/auth/register", {"username": "e2eadmin", "password": "secret123"})
if st != 200:
    st, body = call("POST", "/api/auth/login", {"username": "e2eadmin", "password": "secret123"})
d = json.loads(body); token = d["token"]; print("user:", d["user"]["username"], d["user"]["role"])

# 1) chat stream with citations
st, body = call("POST", "/api/chat/stream", {"question": "公司2025年营业收入是多少？"}, token=token)
events = parse_sse(body)
names = [e[0] for e in events]
print("1) status:", st, "events:", names.count("token"), "tokens,", names[-1])
done = [e[1] for e in events if e[0] == "done"][0]
cites = [e[1] for e in events if e[0] == "citations"][0]["citations"]
print("   answer:", done["answer"][:120].replace("\n", " "))
print("   citations:", len(cites), cites[0]["title"] if cites else "", "| p", cites[0]["page"] if cites else "")
conv_id = done["conversation_id"]
print("   conv_id:", conv_id)

# 2) multi-turn follow-up
st, body = call("POST", "/api/chat/stream", {"question": "同比增长了多少？", "conversation_id": conv_id}, token=token)
events = parse_sse(body)
done2 = [e[1] for e in events if e[0] == "done"][0]
print("2) follow-up answer:", done2["answer"][:160].replace("\n", " "))

# 3) conversation persisted with 4 messages
st, body = call("GET", f"/api/conversations/{conv_id}", token=token)
conv = json.loads(body)
print("3) messages in conv:", len(conv["messages"]), "| title:", conv["title"])

# 4) refusal
st, body = call("POST", "/api/chat/stream", {"question": "推荐我买哪只基金比较好？"}, token=token)
events = parse_sse(body)
done3 = [e[1] for e in events if e[0] == "done"][0]
print("4) refused:", done3["refused"], "| answer:", done3["answer"][:80].replace("\n", " "))

# 5) risk disclosure query (no 风险揭示 docs yet → empty list, no error)
st, body = call("POST", "/api/chat/stream", {"question": "这只基金的风险等级是什么？"}, token=token)
events = parse_sse(body)
risk = [e[1] for e in events if e[0] == "risk"][0]["risk_disclosure"]
done4 = [e[1] for e in events if e[0] == "done"][0]
print("5) risk items:", len(risk), "| not_found:", done4["not_found"], "| answer:", done4["answer"][:100].replace("\n", " "))

# 6) not found
st, body = call("POST", "/api/chat/stream", {"question": "量子计算的最新进展是什么？"}, token=token)
events = parse_sse(body)
done5 = [e[1] for e in events if e[0] == "done"][0]
print("6) not_found:", done5["not_found"], "| answer:", done5["answer"][:80].replace("\n", " "))

# cleanup
st, body = call("DELETE", f"/api/conversations/{conv_id}", token=token)
print("cleanup conv:", st)
for c in json.loads(call("GET", "/api/conversations", token=token)[1])["items"]:
    call("DELETE", f"/api/conversations/{c['id']}", token=token)
from backend.app import db
db.users().delete_many({"username": "e2eadmin"}); db.sessions().delete_many({})
print("E2E DONE")
