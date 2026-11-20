#!/usr/bin/env python3
import json
from pathlib import Path
from src.chrome_client import LineChromeClient

tokens = json.loads((Path.home() / ".line-client" / "tokens.json").read_text())
client = LineChromeClient(auth_token=tokens["auth_token"])

print("正在測試 getContacts (複數) 端點是否可用...\n")
try:
    contact_mids = client.get_all_contact_ids()
    if contact_mids:
        # 只取前 3 個好友 MID 來測試
        sample_mids = contact_mids[:3]
        print(f"準備用以下 MID 測試 getContacts: {sample_mids}\n")
        
        contacts = client.get_contacts(sample_mids)
        print("✓ getContacts 呼叫成功！回傳結果：")
        print(json.dumps(contacts, indent=2, ensure_ascii=False))
    else:
        print("沒有好友 MID。")
except Exception as e:
    print(f"❌ 發生錯誤: {e}")
