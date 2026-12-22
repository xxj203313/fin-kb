import json, time, urllib.request, urllib.error, uuid, sys
sys.path.insert(0, r"D:\fin-kb")

BASE = "http://127.0.0.1:8000"

def call(method, path, body=None, token=None, raw=None, content_type="application/json"):
    headers = {}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8"); headers["Content-Type"] = "application/json"
    if raw is not None:
        data = raw; headers["Content-Type"] = content_type
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8"))
        except Exception:
            return e.code, None

def multipart(fields, filename, content, ctype="application/pdf"):
    boundary = "----fin" + uuid.uuid4().hex
    parts = []
    for k, v in fields.items():
        parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode("utf-8"))
    parts.append(
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{filename}\"\r\nContent-Type: {ctype}\r\n\r\n".encode("utf-8")
        + content + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"

# login as admin (create if missing)
st, d = call("POST", "/api/auth/register", {"username": "tmpadmin", "password": "secret123"})
if st != 200:
    st, d = call("POST", "/api/auth/login", {"username": "tmpadmin", "password": "secret123"})
token = d["token"]
print("admin role:", d["user"]["role"])

# 1) chat without key → 503
st, d = call("POST", "/api/chat/stream", {"question": "公司2025年营业收入是多少？"}, token=token)
print("chat without key (expect 503):", st, d)

# 2) upload real annual report PDF
content = open(r"D:\doc\H2_AN202604241821541125_1.pdf", "rb").read()
body, ctype = multipart({"doc_type": "年报"}, "H2_AN202604241821541125_1.pdf", content)
st, d = call("POST", "/api/documents/upload", raw=body, token=token, content_type=ctype)
print("upload annual report:", st, d)
doc_id = d["id"]
time.sleep(3)
st, doc = call("GET", f"/api/documents/{doc_id}", token=token)
print("doc after processing:", st, doc.get("status"), "| error:", doc.get("error"), "| chunks:", doc.get("chunk_count"), "| title:", doc.get("title"))
# 3) delete doc
st, d = call("DELETE", f"/api/documents/{doc_id}", token=token)
print("delete doc:", st, d)
st, docs = call("GET", "/api/documents", token=token)
print("docs remaining:", len(docs.get("items", [])))
# cleanup admin
from backend.app import db
db.users().delete_many({"username": "tmpadmin"})
db.sessions().delete_many({})
print("done")
