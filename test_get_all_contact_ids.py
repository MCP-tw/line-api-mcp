#!/usr/bin/env python3
import json
from pathlib import Path
from src.chrome_client import LineChromeClient

tokens = json.loads((Path.home() / ".line-client" / "tokens.json").read_text())
client = LineChromeClient(auth_token=tokens["auth_token"])

print("正在測試 get_all_contact_ids 端點...\n")
try:
    contact_ids = client.get_all_contact_ids()
    
    print(f"✓ 成功呼叫！回傳的資料型態是：{type(contact_ids).__name__}")
    if isinstance(contact_ids, list):
        print(f"✓ 總共有 {len(contact_ids)} 筆資料。")
        print("\n前 5 筆資料的原始內容如下：")
        print(json.dumps(contact_ids[:5], indent=2, ensure_ascii=False))
    else:
        print("\n回傳的原始內容如下：")
        print(json.dumps(contact_ids, indent=2, ensure_ascii=False))
        
except Exception as e:
    print(f"❌ 發生錯誤: {e}")
