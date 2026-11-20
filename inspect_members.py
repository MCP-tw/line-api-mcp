#!/usr/bin/env python3
import json
from pathlib import Path
from src.chrome_client import LineChromeClient

tokens = json.loads((Path.home() / ".line-client" / "tokens.json").read_text())
client = LineChromeClient(auth_token=tokens["auth_token"])

print("正在取得前 3 個聊天室並印出它們的 members 結構...\n")
try:
    all_chats_resp = client.get_all_chat_mids()
    chat_mids = all_chats_resp.get("memberChatMids", []) + all_chats_resp.get("invitedChatMids", [])
    
    if chat_mids:
        # 只取前 3 個聊天室來觀察結構
        sample_mids = chat_mids[:3]
        chats_resp = client.get_chats(sample_mids, with_members=True, with_invitees=True)
        
        chats = chats_resp.get("chats", []) if isinstance(chats_resp, dict) else chats_resp
        
        for idx, chat in enumerate(chats):
            print(f"==================================================")
            print(f"聊天室 {idx+1} (MID: {chat.get('chatMid')})")
            print(f"==================================================")
            
            if "members" in chat:
                print("✓ 包含 'members' 欄位，內容如下：")
                print(json.dumps(chat["members"], indent=2, ensure_ascii=False))
            else:
                print("❌ 這筆聊天室資料裡面沒有 'members' 欄位！")
                print("原始完整內容為：")
                print(json.dumps(chat, indent=2, ensure_ascii=False))
            print("\n")
    else:
        print("找不到任何聊天室。")
except Exception as e:
    print(f"發生錯誤: {e}")
