"""CodeForge 演示仓库：提供几个可被提问与检索的示例函数。"""


def add(a: int, b: int) -> int:
    """加法：返回两个数之和。"""
    return a + b


def greet(name: str) -> str:
    """问候：生成带名字的问候语。"""
    return f"hello {name}"


def retry(call, times: int = 3):
    """重试：默认尝试 3 次，全部失败后抛出异常。"""
    for _ in range(times):
        try:
            return call()
        except Exception:
            continue
    raise RuntimeError("retry failed")


def format_weather(city: str, temperature: float) -> str:
    """天气：格式化城市与温度的中文提示。"""
    return f"{city} 当前 {temperature}°C"


if __name__ == "__main__":
    print(greet("CodeForge"))
    print(add(1, 2))
    print(format_weather("广州", 24))
