#!/usr/bin/env python3
import sys
import json
from pathlib import Path
from src.chrome_client import LineChromeClient

query = sys.argv[1] if len(sys.argv) > 1 else "維尼"
query_lower = query.lower()

print(f"正在使用 Chrome API 為您搜尋名稱包含「{query}」的好友，請稍候...\n")

tokens = json.loads((Path.home() / ".line-client" / "tokens.json").read_text())
client = LineChromeClient(auth_token=tokens["auth_token"])

contact_mids = client.get_all_contact_ids()
print(f"✓ 取得 {len(contact_mids)} 位好友 MID，正在比對名稱...\n")

found = False
chunk_size = 100
for i in range(0, len(contact_mids), chunk_size):
    chunk = contact_mids[i:i + chunk_size]
    try:
        chats = client.get_chats(chunk)
        if isinstance(chats, dict):
            chats = chats.get("chats", [])
            
        for chat in chats:
            chat_name = chat.get("chatName", "")
            
            # 從 members 找出非自己的使用者名稱
            if not chat_name and "members" in chat:
                for member in chat["members"]:
                    if member.get("mid") == chat.get("chatMid"):
                        chat_name = member.get("displayName", "")
            
            # 備用提取方式
            if not chat_name and chat.get("chatMid"):
                # 觀察是否有其他的結構
                chat_name = "<未解析到名稱，原始資料無 chatName 或 displayName>"

            mid = chat.get('chatMid')
            
            # 依使用者要求，印出每一位好友的 MID 與名稱
            if chat_name and chat_name != "<未解析到名稱，原始資料無 chatName 或 displayName>":
                print(f"MID: {mid} | 名稱: {chat_name}")
            else:
                # 為了避免洗頻，找不到名稱的縮寫印出，或是您可以透過這裡看 LINE 回傳的結構
                print(f"MID: {mid} | 名稱: 未知 (可檢查原始結構)")
            
            if chat_name and query_lower in chat_name.lower():
                print(f"==================================================")
                print(f"✅ 找到目標！ MID 為: {mid} (名稱: {chat_name})")
                print(f"==================================================")
                found = True
    except Exception as e:
        print(f"❌ 取得資料時發生錯誤: {e}")

if not found:
    print(f"\n❌ 找不到名稱包含「{query}」的好友。")
