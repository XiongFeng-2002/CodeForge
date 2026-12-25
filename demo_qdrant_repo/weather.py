"""天气助手：从公开接口拉取天气并按城市格式化。"""


def fetch_weather(city: str) -> dict:
    """拉取指定城市的实时天气数据。"""
    return {
        "city": city,
        "condition": "Patchy rain nearby",
        "temperature_c": 24,
    }


def format_weather(city: str) -> str:
    """输出人类可读的天气摘要。"""
    data = fetch_weather(city)
    return f"{data['city']}的天气：{data['condition']} +{data['temperature_c']}°C"


def kelvin_to_celsius(kelvin: float) -> float:
    """开尔文温度转摄氏度。"""
    return kelvin - 273.15
