# 给 split_text 加空输入防护测试

参考文件：agentd/textutil.py

目标文件：新建 tests/test_split_text_guard.py

要求：
- 只写这一个文件，pytest 普通函数风格，不要 async / fixture / 参数化
- 覆盖三种输入：
  1. "" → []
  2. "0123456789" 且 limit=10 → ["0123456789"]
  3. "\n\n\n" → []
- 再加一条不变量用例："a" * 25 且 limit=10 时，每段长度 ≤ 10 且 "".join(parts) == "a" * 25
- 不要 import 用不到的东西，不要写解释性注释
