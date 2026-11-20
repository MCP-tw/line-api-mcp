#!/usr/bin/env python3
import json
import sys
from pathlib import Path
from src.client import LineClient

# 取得搜尋關鍵字，預設為 "維尼"
query = sys.argv[1] if len(sys.argv) > 1 else "維尼"
query_lower = query.lower()

print(f"正在為您搜尋名稱包含「{query}」的好友，請稍候...")

# 讀取 Token 並使用 Thrift 協定的 LineClient (解決 Chrome API 404 問題)
tokens = json.loads((Path.home() / '.line-client' / 'tokens.json').read_text())
client = LineClient(auth_token=tokens['auth_token'], auto_login=True)

contact_mids = client.contacts.get_all_contact_ids()
print(f"✓ 成功取得好友名單，共 {len(contact_mids)} 位好友")

found = False
for mid in contact_mids:
    try:
        # 使用 Thrift 的 ContactService 取得好友詳細資料
        c = client.contacts.get_contact(mid)
        
        # 22 是 displayNameOverridden, 2 是 displayName
        name = c.get(22, '') or c.get(2, '') or ''
        
        if query_lower in name.lower():
            print(f"✅ 找到好友「{name}」! MID 為: {mid}")
            found = True
    except Exception:
        pass

if not found:
    print(f"❌ 找不到名稱包含「{query}」的好友。")
