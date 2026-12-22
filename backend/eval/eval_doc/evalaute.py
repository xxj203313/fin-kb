"""RAGAS 评测脚本：基于 text.csv 运行 RAG 检索生成，再用 RAGAS 计算五项指标。

用法：
  python backend/eval/eval_doc/evalaute.py
  python backend/eval/eval_doc/evalaute.py --dataset text.csv --output test_result.csv --limit 2

流程：
  1. 读取数据集（question, ground_truth）；
  2. 逐题调用 RAG：rag.prepare(question) -> contexts，rag.generate_stream(question, contexts) -> answer；
  3. 以硅基流动 deepseek-ai/DeepSeek-V4-Pro 为裁判模型，计算
     Faithfulness / Answer Relevancy / Answer Correctness / Context Precision / Context Recall；
  4. 结果写入 test_result.csv（UTF-8 with BOM），指标为 None/NaN 的统一置为 0。
"""
import argparse
import json
import math
import os
import sys
import time
import warnings
from pathlib import Path
from typing import Any, Dict, List

warnings.filterwarnings("ignore", category=DeprecationWarning)

ROOT = Path(__file__).resolve().parents[3]          # d:\fin-kb
HERE = Path(__file__).resolve().parent              # backend/eval/eval_doc

# 可选的裁判模型配置文件路径（通过环境变量 JUDGE_ENV_PATH 指定；未指定时只用项目 .env）
JUDGE_ENV_PATH = os.getenv("JUDGE_ENV_PATH", "")
# 与项目 RAG 共用的配置文件（本地兜底，已在 .gitignore 中忽略）
PROJECT_ENV_PATH = ROOT / ".env"

from dotenv import load_dotenv  # noqa: E402

# 配置来源优先级：系统/进程环境变量 > 项目 .env（override=False，不覆盖已有环境变量）。
# 若显式指定了 JUDGE_ENV_PATH，则先把该文件作为兜底加载，再加载项目 .env。
for _env_str in (JUDGE_ENV_PATH, str(PROJECT_ENV_PATH)):
    _env = Path(_env_str) if _env_str else None
    if _env is not None and _env.exists():
        load_dotenv(_env, override=False)

if not os.getenv("LLM_API_KEY"):
    print("[提示] 未检测到 LLM_API_KEY：请设置系统环境变量（推荐）或在项目根目录 .env 中配置。")

sys.path.insert(0, str(ROOT))

import pandas as pd  # noqa: E402
from langchain_openai import ChatOpenAI, OpenAIEmbeddings  # noqa: E402

from backend.app import prompts, rag  # noqa: E402

# 裁判模型配置：硅基流动 deepseek-ai/DeepSeek-V4-Pro
JUDGE_MODEL = os.getenv("JUDGE_MODEL", "deepseek-ai/DeepSeek-V4-Pro")
JUDGE_BASE_URL = os.getenv("JUDGE_BASE_URL") or os.getenv("LLM_BASE_URL", "https://api.siliconflow.cn/v1")
JUDGE_API_KEY = os.getenv("JUDGE_API_KEY") or os.getenv("LLM_API_KEY", "")
# Answer Relevancy / Answer Correctness 需要 Embedding
JUDGE_EMBEDDING_MODEL = os.getenv("JUDGE_EMBEDDING_MODEL") or os.getenv("EMBEDDING_MODEL", "BAAI/bge-m3")
JUDGE_EMBEDDING_BASE_URL = os.getenv("JUDGE_EMBEDDING_BASE_URL") or os.getenv("EMBEDDING_BASE_URL") or JUDGE_BASE_URL
JUDGE_EMBEDDING_API_KEY = os.getenv("JUDGE_EMBEDDING_API_KEY") or os.getenv("EMBEDDING_API_KEY") or JUDGE_API_KEY

METRIC_COLUMNS = [
    ("faithfulness", "Faithfulness"),
    ("answer_relevancy", "Answer Relevancy"),
    ("answer_correctness", "Answer Correctness"),
    ("context_precision", "Context Precision"),
    ("context_recall", "Context Recall"),
]


def _clean_score(value: Any) -> float:
    """指标清洗：None/NaN/非数值/越界统一处理为合法分数（默认 0）。"""
    if value is None:
        return 0.0
    try:
        v = float(value)
    except (TypeError, ValueError):
        return 0.0
    if math.isnan(v) or math.isinf(v):
        return 0.0
    if v < 0.0 or v > 1.0:
        return 0.0
    return round(v, 4)


def _clean_response_for_scoring(answer: str) -> str:
    """评分前去掉回答中的引用编号（如 [1][2]）与“根据【参考资料】”前缀。

    RAGAS 的 Faithfulness 会把回答拆成独立陈述再逐条核对；引用编号会被拆成
    “数据来源于参考资料1”这类原文不存在的陈述，导致分数失真。
    仅用于评分，写入结果 CSV 的仍是原始回答。
    """
    import re as _re

    text = _re.sub(r"\[\d{1,3}\]", "", answer or "")
    text = _re.sub(r"^(根据|依据)?\s*【?参考资料】?[，,：:\s]*", "", text.strip())
    return text.strip()


def load_dataset(path: Path) -> List[Dict[str, str]]:
    df = pd.read_csv(path, encoding="utf-8-sig")
    missing = {"question", "ground_truth"} - set(df.columns)
    if missing:
        raise ValueError(f"数据集缺少列：{missing}")
    rows = []
    for _, r in df.iterrows():
        q = str(r["question"]).strip()
        gt = str(r["ground_truth"]).strip()
        if q and gt:
            rows.append({"question": q, "ground_truth": gt})
    return rows


def run_rag(question: str) -> Dict[str, Any]:
    """运行 RAG 检索 + 生成，返回 contexts 与 answer。"""
    try:
        _, citations, _ = rag.prepare(question)
    except Exception as e:  # noqa: BLE001
        print(f"[警告] 检索失败：{e}")
        citations = []
    # 与生成阶段实际提供给 LLM 的上下文保持一致（带文档标题/章节/页码头部），
    # 否则裁判模型看不到归属信息，会把正确回答误判为不忠实。
    contexts = [prompts.build_context_block([c]) for c in citations if c.get("text")]
    try:
        answer = "".join(rag.generate_stream(question, citations)).strip()
    except Exception as e:  # noqa: BLE001
        print(f"[警告] 生成失败：{e}")
        answer = ""
    return {"contexts": contexts, "answer": answer}


def build_ragas():
    from ragas import EvaluationDataset
    from ragas.dataset_schema import SingleTurnSample

    return EvaluationDataset, SingleTurnSample


def score_ragas(samples: List[Dict[str, Any]]) -> List[Dict[str, float]]:
    """调用 RAGAS 计算五项指标，返回与 samples 等长的指标列表。"""
    from ragas import evaluate
    from ragas.embeddings import LangchainEmbeddingsWrapper
    from ragas.llms import LangchainLLMWrapper
    from ragas.metrics import (
        AnswerCorrectness,
        AnswerRelevancy,
        ContextPrecision,
        ContextRecall,
        Faithfulness,
    )
    from ragas.run_config import RunConfig

    EvaluationDataset, SingleTurnSample = build_ragas()

    llm = ChatOpenAI(
        model=JUDGE_MODEL,
        api_key=JUDGE_API_KEY,
        base_url=JUDGE_BASE_URL,
        temperature=0.0,
        timeout=180,
        max_retries=3,
        # 硅基流动的 DeepSeek-V4-Pro 默认开启思考模式，长上下文裁判请求会非常慢；
        # 关闭思考模式后输出为纯 JSON，评测更快且稳定。
        extra_body={"enable_thinking": False},
    )
    embeddings = OpenAIEmbeddings(
        model=JUDGE_EMBEDDING_MODEL,
        api_key=JUDGE_EMBEDDING_API_KEY,
        base_url=JUDGE_EMBEDDING_BASE_URL,
        check_embedding_ctx_length=False,  # 硅基流动不接受 token id 输入
    )
    ragas_llm = LangchainLLMWrapper(llm, bypass_n=True)
    ragas_embeddings = LangchainEmbeddingsWrapper(embeddings)

    metrics = [
        Faithfulness(llm=ragas_llm),
        AnswerRelevancy(llm=ragas_llm, embeddings=ragas_embeddings),
        AnswerCorrectness(llm=ragas_llm, embeddings=ragas_embeddings),
        ContextPrecision(llm=ragas_llm),
        ContextRecall(llm=ragas_llm),
    ]

    dataset = EvaluationDataset(
        samples=[
            SingleTurnSample(
                user_input=s["question"],
                response=_clean_response_for_scoring(s["answer"]),
                retrieved_contexts=s["contexts"],
                reference=s["ground_truth"],
            )
            for s in samples
        ]
    )

    result = evaluate(
        dataset,
        metrics=metrics,
        llm=ragas_llm,
        embeddings=ragas_embeddings,
        run_config=RunConfig(timeout=300, max_retries=5, max_wait=60, max_workers=4),
        raise_exceptions=False,
        show_progress=True,
    )
    df = result.to_pandas()
    out: List[Dict[str, float]] = []
    for i in range(len(samples)):
        row = df.iloc[i] if i < len(df) else {}
        rec = {}
        for key, _ in METRIC_COLUMNS:
            rec[key] = _clean_score(row.get(key) if hasattr(row, "get") else None)
        out.append(rec)
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description="RAGAS 评测：RAG 生成 + 五项指标评估")
    parser.add_argument("--dataset", default=str(HERE / "text.csv"), help="数据集 csv 路径")
    parser.add_argument("--output", default=str(HERE / "test_result.csv"), help="结果 csv 输出路径")
    parser.add_argument("--limit", type=int, default=0, help="仅评测前 N 条（0 表示全部）")
    args = parser.parse_args()

    dataset_path = Path(args.dataset)
    output_path = Path(args.output)
    rows = load_dataset(dataset_path)
    if args.limit and args.limit > 0:
        rows = rows[: args.limit]
    if not rows:
        print("数据集为空")
        return 1

    print(f"裁判模型：{JUDGE_MODEL} @ {JUDGE_BASE_URL}；Embedding：{JUDGE_EMBEDDING_MODEL}")
    print(f"数据集：{dataset_path}（{len(rows)} 条）")

    # 1) 运行 RAG，收集 contexts / answer
    samples: List[Dict[str, Any]] = []
    for i, r in enumerate(rows, 1):
        print(f"[{i}/{len(rows)}] RAG：{r['question'][:60]}")
        rag_out = run_rag(r["question"])
        samples.append(
            {
                "question": r["question"],
                "ground_truth": r["ground_truth"],
                "answer": rag_out["answer"],
                "contexts": rag_out["contexts"],
            }
        )

    # 2) RAGAS 指标
    print("开始 RAGAS 评估...")
    try:
        scores = score_ragas(samples)
    except Exception as e:  # noqa: BLE001
        print(f"[错误] RAGAS 评估失败：{type(e).__name__}: {e}")
        scores = [{key: 0.0 for key, _ in METRIC_COLUMNS} for _ in samples]

    # 3) 写出结果（UTF-8 with BOM）
    columns = [
        "question",
        "ground_truth",
        "answer",
        "contexts",
        "Faithfulness",
        "Answer Relevancy",
        "Answer Correctness",
        "Context Precision",
        "Context Recall",
    ]
    out_rows = []
    for s, sc in zip(samples, scores):
        row = {
            "question": s["question"],
            "ground_truth": s["ground_truth"],
            "answer": s["answer"],
            "contexts": json.dumps(s["contexts"], ensure_ascii=False),
        }
        for key, col in METRIC_COLUMNS:
            row[col] = sc.get(key, 0.0)
        out_rows.append(row)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    df = pd.DataFrame(out_rows, columns=columns)

    def _write_csv(target: Path) -> bool:
        try:
            df.to_csv(target, index=False, encoding="utf-8-sig")
            return True
        except PermissionError:
            return False

    written_path = output_path
    if not _write_csv(output_path):
        # 目标文件被占用（常见于在 Excel/WPS 中打开着该文件）：等待后重试，仍失败则另存带时间戳的文件
        for _ in range(6):
            time.sleep(5)
            if _write_csv(output_path):
                break
        else:
            from datetime import datetime

            written_path = output_path.with_name(f"{output_path.stem}_{datetime.now():%Y%m%d_%H%M%S}{output_path.suffix}")
            if not _write_csv(written_path):
                raise PermissionError(f"无法写入结果文件：{output_path}（请关闭占用该文件的程序后重试）")
            print(f"[警告] {output_path} 被其他程序占用（可能正在 Excel/WPS 中打开），结果已另存为：{written_path}")

    print("\n========== 评测结果（均值） ==========")
    for key, col in METRIC_COLUMNS:
        vals = [sc.get(key, 0.0) for sc in scores]
        print(f"{col:20s}: {sum(vals) / len(vals):.4f}" if vals else f"{col:20s}: N/A")
    all_zero = sum(1 for sc in scores if all(sc.get(key, 0.0) == 0.0 for key, _ in METRIC_COLUMNS))
    if all_zero:
        print(
            f"[警告] 有 {all_zero}/{len(scores)} 条记录五项指标全部为 0，"
            "通常说明裁判模型调用失败（如 API 余额不足、限流或超时），请检查上方日志后重跑。"
        )
    print(f"结果已保存：{written_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
