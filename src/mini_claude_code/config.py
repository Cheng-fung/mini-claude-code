"""
职责：加载环境变量并初始化全局客户端
"""

import os

from anthropic import Anthropic
from dotenv import load_dotenv

load_dotenv(override=True)

client: Anthropic = Anthropic(base_url=os.getenv("ANTHROPIC_BASE_URL"))
MODEL = os.environ["MODEL_ID"]
