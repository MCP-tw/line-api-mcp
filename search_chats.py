#!/usr/bin/env python3
import sys
import json
from pathlib import Path
from src.chrome_client import LineChromeClient

query = sys.argv[1] if len(sys.argv) > 1 else "維尼"
query_lower = query.lower()

print(f"正在使用 Chrome API (get_all_chat_mids + get_chats) 搜尋「{query}」的對話，請稍候...\n")

tokens = json.loads((Path.home() / ".line-client" / "tokens.json").read_text())
client = LineChromeClient(auth_token=tokens["auth_token"])

try:
    print("正在取得所有的聊天室 MID...")
    # 取得所有的聊天室 MID
    all_chats_resp = client.get_all_chat_mids()
    chat_mids = all_chats_resp.get("memberChatMids", []) + all_chats_resp.get("invitedChatMids", [])
    
    # 考慮回傳格式可能是 list
    if not chat_mids and isinstance(all_chats_resp, list):
        chat_mids = all_chats_resp
    
    print(f"✓ 共取得 {len(chat_mids)} 個聊天室/對話 MID，正在比對名稱...\n")
    
    found = False
    chunk_size = 50
    for i in range(0, len(chat_mids), chunk_size):
        chunk = chat_mids[i:i + chunk_size]
        try:
            chats_resp = client.get_chats(chunk, with_members=True, with_invitees=True)
            
            # 解析 chats_resp 結構
            chats = []
            if isinstance(chats_resp, dict):
                chats = chats_resp.get("chats", [])
            elif isinstance(chats_resp, list):
                chats = chats_resp
                
            for chat in chats:
                chat_name = chat.get("chatName", "")
                
                # 從 members 找出非自己的使用者名稱
                if not chat_name and "members" in chat:
                    for member in chat["members"]:
                        if member.get("mid") == chat.get("chatMid"):
                            chat_name = member.get("displayName", "")
                            break
                        elif member.get("mid") != tokens.get("mid"):  # 如果是單獨對話，對方名稱
                            chat_name = member.get("displayName", "")
                
                # 若還是沒名字，試著拿 extra 的資料
                if not chat_name:
                    extra = chat.get("extra", {}).get("groupExtra", {})
                    chat_name = extra.get("memberMids", "未知對話名稱")

                mid = chat.get('chatMid')
                
                if chat_name:
                    print(f"MID: {mid} | 名稱: {chat_name}")
                else:
                    print(f"MID: {mid} | 名稱: 未知")
                
                if chat_name and isinstance(chat_name, str) and query_lower in chat_name.lower():
                    print(f"==================================================")
                    print(f"✅ 找到目標！ MID 為: {mid} (名稱: {chat_name})")
                    print(f"==================================================")
                    found = True
        except Exception as e:
            print(f"❌ 取得 chats [{i}:{i+chunk_size}] 時發生錯誤: {e}")

    if not found:
        print(f"\n❌ 找不到名稱包含「{query}」的對話。")

except Exception as e:
    print(f"❌ 取得所有對話 MID 時發生錯誤: {e}")
