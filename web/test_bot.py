import time
import requests

BASE_URL = "http://127.0.0.1:5077"

def get_status():
    r = requests.get(f"{BASE_URL}/api/bot/status")
    return r.json()

print("1. Waking up the bot...")
requests.post(f"{BASE_URL}/api/bot/start")

state = ""
while state != "READY":
    s = get_status()
    if s["state"] != state:
        state = s["state"]
        print(f"[{time.strftime('%X')}] Bot State changed to: {state} - {s['status_message']}")
    time.sleep(2)

posts = get_status().get("posts", [])
print(f"\n2. Bot is READY! Generated {len(posts)} posts.")
if posts:
    print(f"Sample Top Pick: {posts[0]['content'][:100]}...")

print("\n3. Sending feedback...")
r = requests.post(f"{BASE_URL}/api/bot/feedback", json={"feedback_text": "Make the posts more controversial and punchy."})
print(f"Feedback response: {r.json()}")

state = ""
while state != "READY":
    s = get_status()
    if s["state"] != state:
        state = s["state"]
        print(f"[{time.strftime('%X')}] Bot State changed to: {state} - {s['status_message']}")
    time.sleep(2)

print("\n4. Bot finished processing feedback! Success.")
