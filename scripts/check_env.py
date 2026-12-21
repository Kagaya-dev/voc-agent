"""环境自检：Python 版本 / 依赖 / 模型连通性 / token 用量。"""

import os
import sys
from importlib.metadata import PackageNotFoundError, version

from dotenv import load_dotenv

load_dotenv()


def _pkg_version(name: str) -> str:
    """读取已安装分发包的版本号（langgraph 等模块已不再暴露 __version__）。"""
    try:
        return version(name)
    except PackageNotFoundError:
        return "未安装"


def main() -> None:
    # Windows 终端默认是 GBK 编码，直接打印 emoji/中文会 UnicodeEncodeError，强制 UTF-8 输出
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass

    py = sys.version.split()[0]
    print(f"Python: {py}")
    if not ((3, 10) <= sys.version_info[:2] <= (3, 13)):
        print("⚠️  建议用 Python 3.12（3.15 太新，部分库还没跟上）")

    print(f"langgraph: {_pkg_version('langgraph')}")

    key = os.getenv("DEEPSEEK_API_KEY", "")
    if not key:
        print("❌ 没读到 DEEPSEEK_API_KEY —— 检查 .env 是否在项目根目录")
        return

    from openai import OpenAI, OpenAIError

    client = OpenAI(
        api_key=key,
        base_url=os.getenv("DEEPSEEK_BASE_URL", "http://127.0.0.1:3425/v1"),
        timeout=30,
    )
    try:
        resp = client.chat.completions.create(
            model=os.getenv("DEEPSEEK_MODEL", "deepseek-chat"),
            messages=[{"role": "user", "content": "只回两个字：在线"}],
            max_tokens=10,
        )
    except OpenAIError as exc:  # 自检脚本不该甩原始堆栈给使用者
        print(f"❌ 模型调用失败：{type(exc).__name__}: {exc}")
        return

    print(f"✅ 模型连通：{resp.choices[0].message.content}")
    print(f"   本次 tokens: {resp.usage.total_tokens}（养成看这个数字的习惯）")


if __name__ == "__main__":
    main()
