**项目概述：**

基于 FastAPI + Vue3 + PostgreSQL（pgvector）的多范式 RAG 知识库平台，面向中小规模文档与手册场景，实现纯向量、混合检索、（1～2跳）轻量 GraphRAG + LLM Wiki、Agentic RAG 四种检索策略；界面主要支持权限隔离、数据总览、智能问答/双路对比、知识库管理、知识图谱、Wiki百科、质量评测等功能；

**技术栈：**

Python、FastAPI、Vue3、PostgreSQL（pgvector）、LangGraph、Element Plus、ECharts、pdfplumber；

**核心逻辑：**

v1.0.0版本：

- 两速数据入库：

    快速路径：按源数据文档格式切分逻辑块，通过切片hash校验（复用未改切片）写入向量和分词，事务提交后即可查询；

    慢速路径：基于异步队列，独立进程Woker从队列中获取任务，进行基于切片的图谱抽取（实体关系与消歧）和Wiki编译（实体/切片关联页），并通过120秒租约与40秒attempt续约防止进程崩溃卡死；
- 多范式检索管道：

    通过pgvector HNSW向量索引和jieba + PostgreSQL GIN全文检索，召回向量与原始切片；

    根据混合检索结果，通过1～2跳递归CTE轻量图谱检索实体关系，召回原始切片；

    通过单独开快照，根据问题进行Wiki引用检索，强制召回Wiki引用的原始切片；

    最后通过RRF融合名次，再重排，得到最终原文切片；
- 有界Agentic RAG控制流与防护：

    通过LangGraph实现检索编排：路由/检索/分级/改写/生成/验引；

    以最多2轮改写、最多1次重生成、递归限制锁死执行上限，结合简单快路径+上下文/Token量进行成本控制；
- PDF表格结构化清洗与原页引用：

    通过pdfplumber处理稀疏横线表粘连、超长表按行（重复表头）切分与表内正文去重，并记录块级坐标；

    原页引用时，整合有效切片并绘制；当切片范围不变且只有位置变化时，保留回答并刷新坐标；若范围改变，则回答失效；
- SQL单层RBAC权限防护与两类撤权校验：

    在所有检索SQL种增加角色权限与活体切片校验，事务内开启HNSW迭代扫描防止召回坍塌；

    在数据入库前、远端重排返回后、SSE自定义事件、尾部正文、引用发送前，均复核权限；
- 四档质量评测：

    基于四种检索策略：纯向量、混合、图谱/百科、智能体，平均Recall@5从92.31%提升到99.36%，MRR排名从0.901提升到0.968；智能体相对纯向量平均延迟多1.3秒、Token成本增多约20%；

v1.0.1版本：

- 增加用户会话的持久化存储功能，保证登出登录后，用户会话的恢复；会话恢复通过整合落库的会话记录和trace中记录的切片实现；

- 消融评测界面中，优化创建评测运行时，界面阻塞问题，以及界面展示等待效果；

**整体架构：**
<img width="1128" height="538" alt="架构" src="https://github.com/user-attachments/assets/d9c943bc-f956-400f-841c-6a104ef0a050" />

**LangGraph编排图：**
<img width="1062" height="431" alt="LangGraph结构图" src="https://github.com/user-attachments/assets/a87109a3-35ab-403b-9417-94bd40276634" />

**总览：**
<img width="1272" height="636" alt="总览" src="https://github.com/user-attachments/assets/5da61e8e-2af4-45f9-aaab-81ab66f9dc49" />

**消融测评：**
<img width="1272" height="636" alt="消融测评1" src="https://github.com/user-attachments/assets/d60a2dbb-a3d7-40b3-bfb9-9ab1997ffce0" />
<img width="1272" height="636" alt="消融测评2" src="https://github.com/user-attachments/assets/112e1404-2b82-4360-a6f5-f0a02ac6d781" />

**智能问答：**
<img width="1272" height="636" alt="问答-双路对比" src="https://github.com/user-attachments/assets/bb735881-b548-425a-9b81-6bdc73f180db" />
<img width="1272" height="636" alt="问答-表格引用" src="https://github.com/user-attachments/assets/8dd8e439-5214-4665-b29b-33b53cd3e107" />
<img width="1272" height="636" alt="问答-据答" src="https://github.com/user-attachments/assets/238a2dc7-b9e5-4d1c-8a12-8fb26894df3e" />

**知识库管理：**
<img width="1272" height="636" alt="知识库" src="https://github.com/user-attachments/assets/91ec1102-60e1-4f18-bbf8-4246d89e2a05" />
<img width="1272" height="636" alt="知识库管理" src="https://github.com/user-attachments/assets/dd35fbc3-3906-4c8a-b4e9-e511ce9b6aa5" />

**知识图谱：**
<img width="1272" height="636" alt="图谱" src="https://github.com/user-attachments/assets/a81540a4-7d06-453b-b57d-180d157212e4" />

**Wiki百科：**
<img width="1272" height="636" alt="Wiki" src="https://github.com/user-attachments/assets/94dfa3ef-1e40-496e-9b0f-c227aad8c606" />

