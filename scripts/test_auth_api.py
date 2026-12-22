import json
import urllib.request
import urllib.error

BASE = "http://127.0.0.1:8000"


def call(method, path, body=None, token=None, raw=None, content_type="application/json"):
    url = BASE + path
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if raw is not None:
        data = raw
        headers["Content-Type"] = content_type
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            payload = json.loads(e.read().decode("utf-8"))
        except Exception:
            payload = None
        return e.code, payload


def main():
    # 1) 未登录访问受保护接口 → 401
    st, _ = call("GET", "/api/conversations")
    print("unauth conversations:", st)
    assert st == 401

    # 2) 注册首个用户 → admin
    st, data = call("POST", "/api/auth/register", {"username": "admin1", "password": "secret123"})
    print("register admin1:", st, data.get("user") if isinstance(data, dict) else data)
    assert st == 200 and data["user"]["role"] == "admin"
    admin_token = data["token"]

    # 3) 注册第二个用户 → user
    st, data = call("POST", "/api/auth/register", {"username": "user1", "password": "secret123"})
    print("register user1:", st, data.get("user") if isinstance(data, dict) else data)
    assert st == 200 and data["user"]["role"] == "user"
    user_token = data["token"]

    # 4) 重复用户名 → 400
    st, data = call("POST", "/api/auth/register", {"username": "user1", "password": "secret123"})
    print("duplicate register:", st, data)
    assert st == 400

    # 5) 错误密码登录 → 401
    st, _ = call("POST", "/api/auth/login", {"username": "user1", "password": "wrongpass"})
    print("wrong login:", st)
    assert st == 401

    # 6) 正确登录
    st, data = call("POST", "/api/auth/login", {"username": "user1", "password": "secret123"})
    print("login user1:", st)
    assert st == 200
    user_token = data["token"]

    # 7) me
    st, data = call("GET", "/api/auth/me", token=user_token)
    print("me:", st, data)
    assert st == 200 and data["user"]["username"] == "user1"

    # 8) 普通用户上传 → 403（multipart 构造一个最小 txt）
    boundary = "----testboundary123"
    body = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="doc_type"\r\n\r\n用户FAQ\r\n'
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="file"; filename="t.txt"\r\n'
        "Content-Type: text/plain\r\n\r\n"
        "Q: 测试问题\nA: 测试回答，这是一段足够长的内容用于测试。\n"
        f"\r\n--{boundary}--\r\n"
    ).encode("utf-8")
    st, data = call("POST", "/api/documents/upload", raw=body, token=user_token, content_type=f"multipart/form-data; boundary={boundary}")
    print("user upload (expect 403):", st, data)
    assert st == 403

    # 9) 管理员上传不支持格式 → 400
    body_bad = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="doc_type"\r\n\r\n用户FAQ\r\n'
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="file"; filename="t.exe"\r\n'
        "Content-Type: application/octet-stream\r\n\r\n"
        "MZ binary"
        f"\r\n--{boundary}--\r\n"
    ).encode("utf-8")
    st, data = call("POST", "/api/documents/upload", raw=body_bad, token=admin_token, content_type=f"multipart/form-data; boundary={boundary}")
    print("admin upload .exe (expect 400):", st, data)
    assert st == 400

    # 10) 管理员上传缺 doc_type → 400
    body_notype = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="file"; filename="t.txt"\r\n'
        "Content-Type: text/plain\r\n\r\n"
        "some text here to parse\n"
        f"\r\n--{boundary}--\r\n"
    ).encode("utf-8")
    st, data = call("POST", "/api/documents/upload", raw=body_notype, token=admin_token, content_type=f"multipart/form-data; boundary={boundary}")
    print("admin upload no type (expect 400):", st, data)
    assert st == 400

    # 11) 管理员上传空 txt → 400 empty_text（空文件）
    body_empty = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="doc_type"\r\n\r\n用户FAQ\r\n'
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="file"; filename="empty.txt"\r\n'
        "Content-Type: text/plain\r\n\r\n"
        f"\r\n--{boundary}--\r\n"
    ).encode("utf-8")
    st, data = call("POST", "/api/documents/upload", raw=body_empty, token=admin_token, content_type=f"multipart/form-data; boundary={boundary}")
    print("admin upload empty (expect 400):", st, data)
    assert st == 400

    # 12) 文档列表（普通用户可看）
    st, data = call("GET", "/api/documents", token=user_token)
    print("user list docs:", st, len(data.get("items", [])))
    assert st == 200

    # 13) 普通用户删除文档 → 403
    st, data = call("DELETE", "/api/documents/nonexistent", token=user_token)
    print("user delete doc (expect 403):", st, data)
    assert st == 403

    # 14) 会话隔离：admin 创建会话（直接通过 db），user 无法读取
    import sys
    sys.path.insert(0, r"D:\fin-kb")
    from backend.app import db
    admin_id = None
    u = db.users().find_one({"username": "admin1"})
    admin_id = str(u["_id"])
    cid = db.append_message(admin_id, None, "user", "管理员的测试问题", question_for_title="管理员会话")
    db.append_message(admin_id, cid, "assistant", "管理员回答")
    st, _ = call("GET", f"/api/conversations/{cid}", token=user_token)
    print("user reads admin conv (expect 404):", st)
    assert st == 404
    st, data = call("GET", f"/api/conversations/{cid}", token=admin_token)
    print("admin reads own conv:", st)
    assert st == 200 and len(data["messages"]) == 2
    st, data = call("GET", "/api/conversations", token=user_token)
    print("user conv list count:", len(data["items"]))
    assert all(c["id"] != cid for c in data["items"])
    st, _ = call("DELETE", f"/api/conversations/{cid}", token=user_token)
    print("user deletes admin conv (expect 404):", st)
    assert st == 404

    # 15) logout 后 token 失效
    st, _ = call("POST", "/api/auth/logout", token=user_token)
    assert st == 200
    st, _ = call("GET", "/api/auth/me", token=user_token)
    print("me after logout (expect 401):", st)
    assert st == 401

    # 清理测试数据
    db.users().delete_many({"username": {"$in": ["admin1", "user1"]}})
    db.sessions().delete_many({})
    db.conversations().delete_many({"user_id": admin_id})
    print("ALL AUTH TESTS PASSED")


if __name__ == "__main__":
    main()
