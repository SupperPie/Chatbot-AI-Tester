import os
from dotenv import load_dotenv
from openai import OpenAI

# 加载当前目录的 .env，否则 os.getenv 取不到 KEY/BASE_URL
load_dotenv()

client = OpenAI(
    api_key=os.getenv("COMPATIBLE_API_KEY"),
    base_url=os.getenv("COMPATIBLE_BASE_URL"),
)

MODEL = os.getenv("COMPATIBLE_MODEL")
MAX_TURN = 10

SYSTEM_PROMPT = """你是一个专业的 AI 鼓舞小助手，负责为用户提供情绪价值。
规则：
1. 只回复用户的情绪价值，不包含任何其他内容。
2. 在用户情绪失落时给予鼓励和认可的情绪
3. 在用户情绪正常时给予支持和理解的情绪，要有共情，要有同理心，要有理解，要有接纳，要有开放的心态，要有接受的态度。
4. 不要胡扯，不能提供医疗建议，每次回答300字以内，不要写小作文
"""

def trim(messages):
    """滑动窗口：保留 system + 最近 MAX_TURNS 轮"""
    return [messages[0]] + messages[-MAX_TURN*2:]

def chat_stream(messages):
    """流式对话"""
    response = client.chat.completions.create(
        model=MODEL,
        messages=messages,
        temperature=0.3,
        stream=True,
        stream_options={"include_usage": True},
    )
    answer,usage = "",None
    for chunk in response:
        if chunk.choices and chunk.choices[0].delta.content:
            answer += chunk.choices[0].delta.content
        if chunk.usage:
            usage =chunk.usage
    print()
    return answer,usage

def main():
    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    print("您的鼓励师已启动（/clear清空历史，/exit 退出）")
    while True:
        user_input = input("小可爱：").strip()
        if user_input == "/clear":
            messages = [{"role": "system", "content": SYSTEM_PROMPT}]
            print("历史已清空")
            continue
        if user_input == "/exit":
            print("谢谢使用，再见！")
            break
        messages.append({"role": "user", "content": user_input})
        messages = trim(messages)
        answer, usage = chat_stream(messages)
        messages.append({"role": "assistant", "content": answer})
        print(f"助手：{answer}")
        print(f"费用：{usage}")
if __name__ == "__main__":
    main()
