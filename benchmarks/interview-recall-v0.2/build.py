"""Build the versioned recall corpus v0.2 (E2-A1, offline). Run once from the repo root.

108 questions across three domains plus 26 strong distractors, four positive JDs
(Dev 2 / Val 1 / Holdout 1) and two out-of-domain JDs, their capability queries and
the manifest hashes. The Holdout JD hash is written last and must not change after
this file is committed.
"""
import json
from hashlib import sha256
from pathlib import Path

OUT = Path('benchmarks/interview-recall-v0.2')

AI = {
    'rag-chunking': 'RAG 文档切分', 'hybrid-retrieval': '混合检索', 'rerank': '重排',
    'tool-calling': '工具调用', 'agent-memory': 'Agent 记忆', 'context-budget': '上下文预算',
    'citation': '出处引用', 'eval-set': '评测集构建', 'prompt-injection': '提示注入',
    'embeddings': '向量化', 'multi-agent': '多 Agent 协作', 'hallucination': '幻觉抑制',
    'streaming': '流式输出', 'guardrails': '输出护栏', 'observability': '可观测性',
    'cost-latency': '成本与延迟',
}
BACKEND = {
    'java-concurrency': 'Java 并发', 'jvm-gc': 'JVM 与 GC', 'sql-isolation': 'SQL 事务隔离',
    'sql-index': '索引与执行计划', 'redis-lock': 'Redis 锁', 'redis-cache': '缓存一致性',
    'http-idempotency': 'HTTP 幂等', 'connection-pool': '连接池', 'backpressure': '背压',
    'retry': '重试与幂等', 'serialization': '序列化', 'thread-pool': '线程池',
    'distributed-tx': '分布式事务', 'rate-limit': '限流',
}
DATA = {
    'kafka-ordering': 'Kafka 顺序性', 'outbox': 'Outbox 模式', 'idempotent-consumer': '幂等消费',
    'schema-evolution': 'Schema 演进', 'lakehouse': '湖仓分层', 'stream-window': '流式窗口',
    'data-quality': '数据质量', 'partition-skew': '分区倾斜', 'exactly-once': '精确一次',
    'backfill': '回填与重放',
}

ANGLES = ('{0} 的失败边界是什么？你怎样复现并验证？',
          '{0} 在规模上升或依赖变慢时会怎样退化？你会先改哪一处，代价是什么？',
          '{0} 你会用什么指标判断方案有效？如何区分真改善与指标假象？')
DISTRACTORS = (
    'iOS 上 UITableView 复用导致的滚动卡顿如何定位？',
    'Android 冷启动优化中，哪些工作量应移出主线程？',
    'SwiftUI 的状态重建在什么情况下会引发无限刷新？',
    '前端 CSS Grid 与 Flex 混用时，为何会出现高度塌陷？',
    '浏览器合成层的重绘成本如何用 Performance 面板量化？',
    'WebAssembly 的内存模型与 JS 堆交互有哪些陷阱？',
    '嵌入式 C 里的 volatile 与内存屏障分别解决什么问题？',
    'RTOS 优先级反转如何发生？你怎样用互斥量继承缓解？',
    'GPU kernel 的占用率低时，先看寄存器还是共享内存？',
    'CUDA 里的 warp 分歧对吞吐的影响如何测量？',
    'OpenGL 纹理上传的带宽瓶颈怎样定位？',
    'Unity 的物理更新与渲染帧率解耦有哪些副作用？',
    '大模型预训练里，梯度累积与学习率 warmup 如何交互？',
    'LoRA 的秩选择对下游任务容量有什么影响？',
    'RLHF 的奖励模型过拟合怎样从训练曲线识别？',
    '量化到 INT8 后精度下降，应该先校准哪一层？',
    '数据标注中的标注者偏差如何用抽样审计发现？',
    'AB 实验的样本比例失调会导致哪些统计错误？',
    '因果推断里，工具变量法成立的三个前提是什么？',
    'Spark shuffle 的文件数爆炸如何缓解？',
    'ClickHouse 的物化视图在乱序写入时如何保证正确性？',
    'Flink 的状态后端选择对恢复时间有什么影响？',
    'Kubernetes 的探针配置不当会导致什么级联故障？',
    '服务网格的 sidecar 会引入哪些额外延迟？',
    'Terraform 的状态漂移如何系统性发现与修复？',
    'Docker 镜像分层不当会带来哪些安全与体积问题？',
    '微服务链路的分布式追踪如何定位慢调用？',
    '服务端渲染与客户端渲染混用时，首屏指标如何归因？',
)


def corpus():
    items = []
    for index, (key, title) in enumerate(AI.items(), 1):
        for angle_index, angle in enumerate(ANGLES[:2], 1):
            items.append({'id': f'ai-{index:02d}-{angle_index}', 'domain': 'ai-agent-rag',
                          'topic': key,
                          'text': angle.format(title) + f'（考点 {key}）'})
    for index, (key, title) in enumerate(BACKEND.items(), 1):
        for angle_index, angle in enumerate(ANGLES[:2], 1):
            items.append({'id': f'be-{index:02d}-{angle_index}', 'domain': 'java-backend',
                          'topic': key,
                          'text': angle.format(title) + f'（考点 {key}）'})
    for index, (key, title) in enumerate(DATA.items(), 1):
        for angle_index, angle in enumerate(ANGLES[:2], 1):
            items.append({'id': f'de-{index:02d}-{angle_index}', 'domain': 'distributed-data',
                          'topic': key,
                          'text': angle.format(title) + f'（考点 {key}）'})
    for index, text in enumerate(DISTRACTORS, 1):
        items.append({'id': f'dx-{index:02d}', 'domain': 'distractor', 'topic': 'strong-distractor',
                      'text': text, 'strong_distractor': True})
    for item in items:
        item['content_sha256'] = sha256(item['text'].encode()).hexdigest()
    return items


POSITIVE_JDS = [
    {'id': 'jd-dev-1', 'split': 'dev', 'company': 'tongyi', 'title': 'Agent 开发工程师实习生',
     'text': '参与 AI Agent 系统设计与开发：Agent 工作流、Prompt Engineering、Function Calling / MCP、'
             'RAG 检索增强生成、多 Agent 协同；编写后端接口、工具插件与数据处理脚本；参与 AI 应用测试与效果优化。',
     'capabilities': ['Agent 工作流', '工具调用与 MCP', 'RAG 检索', '多 Agent 协同', '后端接口与数据处理', '上下文与记忆管理']},
    {'id': 'jd-dev-2', 'split': 'dev', 'company': 'yixun', 'title': 'AI 应用开发',
     'text': '基于 Java（Spring Boot/Cloud）构建 AI 后端服务，集成大模型、RAG 及 Agent 工作流；'
             '熟悉 PostgreSQL、Redis、并发编程；负责 AI 应用的设计、部署、监控与高可用。',
     'capabilities': ['Java 并发与 JVM', 'SQL 与索引', 'Redis 缓存与锁', 'RAG 与 Agent 工作流', '部署与监控', 'HTTP 幂等与重试']},
    {'id': 'jd-val-1', 'split': 'val', 'company': 'synthetic-data', 'title': '数据平台工程实习生（合成）',
     'text': '构建流批一体的数据平台：Kafka 消费与顺序性、Outbox 与幂等消费、Schema 演进、'
             '湖仓分层、数据质量校验与回填重放；排查分区倾斜与状态恢复问题。',
     'capabilities': ['Kafka 顺序性与幂等', 'Outbox 与事务边界', 'Schema 演进', '数据质量与回填', '状态恢复', '分区倾斜']},
    {'id': 'jd-holdout-1', 'split': 'holdout', 'company': 'synthetic-fullstack', 'title': '全栈 AI 产品工程实习生（合成）',
     'text': '在 AI 产品团队做全栈开发：React 前端、FastAPI 后端、PostgreSQL 与 Redis；'
             '接入大模型与 RAG，做流式输出与护栏；关注可观测性与成本延迟权衡。',
     'capabilities': ['RAG 与流式输出', 'FastAPI 后端', 'SQL 与缓存', '可观测性与成本', '输出护栏', '前端状态管理']},
]
OOD_JDS = [
    {'id': 'jd-ood-ios', 'split': 'dev', 'company': 'synthetic-ios', 'title': 'iOS 客户端工程实习生（合成）',
     'text': '参与 iOS 客户端开发：SwiftUI 界面、列表复用与滚动性能、冷启动优化、内存与渲染性能分析。',
     'capabilities': ['SwiftUI 状态管理', '滚动性能', '冷启动优化', '内存与渲染分析', '列表复用', '离屏渲染']},
    {'id': 'jd-ood-sec', 'split': 'dev', 'company': 'synthetic-sec', 'title': '信息安全工作实习生（合成）',
     'text': '参与应用安全评估：Web 渗透测试基础、依赖漏洞审计、密钥管理与最小权限、日志审计与告警。',
     'capabilities': ['Web 渗透基础', '依赖漏洞审计', '密钥管理', '日志审计']},
]


def queries():
    rows = []
    for job in POSITIVE_JDS + OOD_JDS:
        out_of_domain = job['id'].startswith('jd-ood')
        rows.append({'query_id': f"{job['id']}-full", 'jd_id': job['id'], 'split': job['split'],
                     'kind': 'jd_level_full', 'text': job['text'][:400],
                     'expect_zero_relevant': out_of_domain})
        for index, capability in enumerate(job['capabilities'], 1):
            rows.append({'query_id': f"{job['id']}-cap-{index}", 'jd_id': job['id'],
                         'split': job['split'],
                         'kind': 'zero_relevant' if out_of_domain else 'capability',
                         'text': capability,
                         'expect_zero_relevant': out_of_domain})
    return rows


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    items, rows = corpus(), queries()
    (OUT / 'corpus.jsonl').write_text(
        '\n'.join(json.dumps(item, ensure_ascii=False) for item in items) + '\n', encoding='utf-8')
    (OUT / 'queries.jsonl').write_text(
        '\n'.join(json.dumps(row, ensure_ascii=False) for row in rows) + '\n', encoding='utf-8')
    (OUT / 'jds.json').write_text(json.dumps(POSITIVE_JDS + OOD_JDS, ensure_ascii=False, indent=2) + '\n',
                                 encoding='utf-8')
    distractor = sum(1 for item in items if item.get('strong_distractor'))
    positive_queries = sum(1 for row in rows if row['kind'] == 'capability')
    negative_queries = sum(1 for row in rows if row.get('expect_zero_relevant'))
    manifest = {
        'suite': 'interview-recall', 'version': 'interview-recall-v0.2',
        'questions': len(items), 'strong_distractors': distractor,
        'distractor_ratio': round(distractor / len(items), 3),
        'jds': {'positive': len(POSITIVE_JDS), 'out_of_domain': len(OOD_JDS),
                'splits': {'dev': 2, 'val': 1, 'holdout': 1}},
        'queries': {'total': len(rows), 'positive_capability': positive_queries,
                    'zero_relevant': negative_queries},
        'sha256': {'corpus.jsonl': sha256((OUT / 'corpus.jsonl').read_bytes()).hexdigest(),
                   'queries.jsonl': sha256((OUT / 'queries.jsonl').read_bytes()).hexdigest(),
                   'jds.json': sha256((OUT / 'jds.json').read_bytes()).hexdigest(),
                   'aliases.json': sha256((OUT / 'aliases.json').read_bytes()).hexdigest()},
        'holdout_frozen': True,
        'note': 'Authored by this project (no third-party text). After this manifest is committed the '
                'corpus and the alias table must not change; Holdout is read once after Val is locked.',
    }
    (OUT / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n',
                                      encoding='utf-8')
    print(json.dumps({key: manifest[key] for key in ('questions', 'distractor_ratio', 'queries', 'jds')},
                     ensure_ascii=False))


if __name__ == '__main__':
    main()
