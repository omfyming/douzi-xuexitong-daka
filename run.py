"""启动入口

start.bat 里不写中文路径（cmd 按 OEM 代码页读批处理，中文会变问号），
所以统一从项目根的 run.py 进来，再由这里转到 app/main/start.py。
"""
import os
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
os.chdir(BASE_DIR)
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from app.main import start

if __name__ == "__main__":
    start.main()
