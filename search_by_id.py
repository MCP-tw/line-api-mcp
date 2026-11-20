#!/usr/bin/env python3
import sys
import json
from pathlib import Path
from src.chrome_client import LineChromeClient

userid = sys.argv[1] if len(sys.argv) > 1 else "copyali"

print(f"正在使用 Chrome API (find_contact_by_userid) 搜尋 LINE ID: 「{userid}」...\n")

tokens = json.loads((Path.home() / ".line-client" / "tokens.json").read_text())
client = LineChromeClient(auth_token=tokens["auth_token"])

try:
    contact = client.find_contact_by_userid(userid)
    
    if contact:
        print(f"✓ 成功找到使用者！")
        print(f"==================================================")
        print(json.dumps(contact, indent=2, ensure_ascii=False))
        print(f"==================================================")
        
        mid = contact.get("mid")
        name = contact.get("displayName", "未知名稱")
        
        if mid:
            print(f"✅ 目標 MID 為: {mid} (名稱: {name})")
            print(f"\n現在您可以使用以下指令來傳送訊息給他：")
            print(f"""python -c "import json; from pathlib import Path; from src.chrome_client import LineChromeClient; tokens = json.loads((Path.home() / '.line-client' / 'tokens.json').read_text()); client = LineChromeClient(auth_token=tokens['auth_token']); client.send_message('{mid}', '哈囉'); print('✅ 訊息發送成功！')" """)
        else:
            print("❌ 回傳資料中沒有包含 MID，請檢查上方回傳的結構。")
    else:
        print(f"❌ 找不到 LINE ID 為「{userid}」的使用者。")

except Exception as e:
    print(f"❌ 發生錯誤: {e}")
