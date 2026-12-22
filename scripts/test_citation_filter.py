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
        with urllib.request.urlopen(req, timeout=120) as r:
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

st, body = call("POST", "/api/auth/register", {"username": "citecheck", "password": "secret123"})
if st != 200:
    st, body = call("POST", "/api/auth/login", {"username": "citecheck", "password": "secret123"})
token = json.loads(body)["token"]

questions = [
    "公司2025年营业收入是多少？",
    "北京天际数字技术股份公司的法定代表人是谁？",
    "公司有没有控股股东和实际控制人？",
    "公司2025年面临哪些重大风险？",
    "计划如何强化融资服务保障？",
    "人工智能中小企业创业支持计划提出三年内新培育多少家专精特新小巨人企业？",
]
for q in questions:
    st, body = call("POST", "/api/chat/stream", {"question": q}, token=token)
    evs = parse_sse(body)
    done = [e[1] for e in evs if e[0] == "done"][0]
    cites = [e[1] for e in evs if e[0] == "citations"][0]["citations"]
    ans = done["answer"]
    used = sorted(set(int(x) for x in re.findall(r"\[(\d{1,3})\]", ans)))
    got = sorted(c["index"] for c in cites)
    ok = used == got
    print(("OK " if ok else "BAD"), q, "| used:", used, "| returned:", got)
    if not ok:
        print("    answer:", ans[:200].replace("\n", " "))
        print("    cites:", [(c["index"], c["title"][:20]) for c in cites])
    else:
        for c in cites:
            print("     ", c["index"], c["doc_type"], c["title"][:24], "p", c["page"], c["section"][:30])
    call("DELETE", f"/api/conversations/{done['conversation_id']}", token=token)

from backend.app import db
db.users().delete_many({"username": "citecheck"}); db.sessions().delete_many({})
print("CITE CHECK DONE")
