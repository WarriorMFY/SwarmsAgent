注意：此文件LLM只读！！！

如何最大化利用我们唯一真正稀缺的资源：人类的时间和注意力。
工作流Agent应用开发 = Node1(LLM + Tool + Prompt)=Agent + Node2 + ... = 以“将多Agent应用抽象为拓扑图”，通过将每个Agent抽象为节点，而将它们之间的协作抽象为“有向边”，形成具有严格确定性的“多Agent团队”！是多Agent应用设计的一种有效方式。

**场景适配**；
本质上一个***具体场景**拥有一个***适配的工作流模式=工作流Agent应用**。
**工作流变化**
1.拓扑结构
    概述：(随着场景复杂度提升，工作流复杂度也同步提升！但是：简单设计优先原则，必要时再增加复杂度！)
    【节点变化】
    1.1 单节点-单Agent应用
    1.2 多节点-多Agent应用(重点)
        1.2.1 链式工作流
        1.2.2 树型工作流
        1.2.3 ...
    【连接变化】
    1.1 单向连接
    1.2 双向连接

2.节点设计
    概述：本质上每个节点都是“总场景”中一个相对独立的“子场景”，每个子场景都包含：1.独立任务(要干啥?)。2.独立Agent(如何干?)。
    【Agent/节点设计】 = LLM + Tool + Prompt
    2.1 拉尔夫循环(RALPH LOOP)节点
        概述：一言以蔽之“一切皆循环也！”
        模式:
            【外部接口】
                1.输入提示词(input)
                2.输出提示词(output)
                ...
            【内部实现】
                messages = [node_prompt, input, xxx]//---->初始提示词构成，根据场景组合
                while True:
                    response = LLM(messages, tools)

                    if response has no tool_calls || maxLoop > n://让llm判断何时结束，但是也可以加硬退出条件避免无限循环，根据场景选
                        return response.content

                    for call in response.tool_calls:
                        result = execute_tool(call.name, call.arguments)
                        messages.append(tool_result(call.id, result))
                    
    2.2 ...




**开发总结**