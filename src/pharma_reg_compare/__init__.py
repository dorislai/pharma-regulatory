"""不需要對話的法規比對流程。

輸入一份文件，跑完六個固定步驟，輸出一份比對報告。程式掌控每一步；
語言模型（「大腦」）只在兩個地方被呼叫：判斷送審機構、逐項判定。

    ① 讀文件              程式
    ② 判斷送審機構        大腦（也可以用參數直接指定，就不呼叫大腦）
    ③ 取出條文並鎖定版本  程式（讀專案裡的 data/ 快照，不連網路）
    ④ 逐項判定            大腦
    ⑤ 核對每一段引述      程式
    ⑥ 寫報告              程式

每一步都是普通的 Python 函式（pipeline.py），不裝 LangGraph 也能依序呼叫、也能測試。
LangGraph 的流程外殼在 graph.py，LangChain 的模型接線在 brain_langchain.py，兩者都是選用的。

抓法規、核對引述的程式在另一個套件 pharma_reg_mcp，那裡不呼叫任何語言模型。
"""

from pharma_reg_mcp import __version__

__all__ = ["__version__"]
