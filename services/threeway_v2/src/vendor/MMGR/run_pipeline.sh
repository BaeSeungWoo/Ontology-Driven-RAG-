#!/usr/bin/env bash
set -euo pipefail

MAIN_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$MAIN_DIR"

PYTHON="${PYTHON:-python3}"
CORPUS_NAME="${CORPUS_NAME:-corpus}"
RUN_NAME="${RUN_NAME:-$CORPUS_NAME}"
INPUT_DIR="${INPUT_DIR:-input/struct}"
RUN_DIR="${RUN_DIR:-outputs/$RUN_NAME}"

STRUCT_JSON_DIR="${STRUCT_JSON_DIR:-$RUN_DIR/struct_json}"
TEXT_ONLY_DIR="${TEXT_ONLY_DIR:-$RUN_DIR/text_only}"
CORPUS_DIR="${CORPUS_DIR:-$RUN_DIR/corpus}"
CORPUS_JSON="${CORPUS_JSON:-$CORPUS_DIR/corpus_chunks.json}"
CORPUS_PROVENANCE_JSON="${CORPUS_PROVENANCE_JSON:-$CORPUS_DIR/corpus_chunks_provenance.json}"
CORPUS_STATS_JSON="${CORPUS_STATS_JSON:-$CORPUS_DIR/corpus_chunks_stats.json}"
HIPPORAG_BASE_DIR="${HIPPORAG_BASE_DIR:-$RUN_DIR/hipporag2_workspace}"
EVIDENCE_DIR="${EVIDENCE_DIR:-$RUN_DIR/evidence}"
QUESTIONS_DIR="${QUESTIONS_DIR:-$RUN_DIR/questions}"
QUESTIONS_JSON="${QUESTIONS_JSON:-$QUESTIONS_DIR/questions.json}"
QUESTIONS_PARQUET="${QUESTIONS_PARQUET:-$QUESTIONS_DIR/questions.parquet}"
QUESTIONS_STATS_JSON="${QUESTIONS_STATS_JSON:-$QUESTIONS_DIR/generation_stats.json}"
JUDGMENTS_JSONL="${JUDGMENTS_JSONL:-$RUN_DIR/check_correct/check_correct_judgments.jsonl}"
CHECK_SUMMARY_JSON="${CHECK_SUMMARY_JSON:-$RUN_DIR/check_correct/check_correct_summary.json}"
CHECKED_JSON="${CHECKED_JSON:-$QUESTIONS_DIR/questions_checked_pass2.json}"
CHECKED_PARQUET="${CHECKED_PARQUET:-$QUESTIONS_DIR/questions_checked_pass2.parquet}"
FLAGGED_JSON="${FLAGGED_JSON:-$QUESTIONS_DIR/questions_flagged_pass2.json}"
PREDICTIONS_JSON="${PREDICTIONS_JSON:-$RUN_DIR/predictions/hipporag2_predictions_pass2.json}"
QUERY_TRACES_JSON="${QUERY_TRACES_JSON:-$RUN_DIR/predictions/hipporag2_query_traces_pass2.json}"
GENERATION_EVAL_JSON="${GENERATION_EVAL_JSON:-$RUN_DIR/evaluation/hipporag2_generation_eval_pass2.json}"
RETRIEVAL_EVAL_JSON="${RETRIEVAL_EVAL_JSON:-$RUN_DIR/evaluation/hipporag2_retrieval_eval_pass2.json}"

MODEL_NAME="${MODEL_NAME:-gpt-4o-mini}"
EMBED_MODEL="${EMBED_MODEL:-text-embedding-3-large}"
BASE_URL="${BASE_URL:-https://api.openai.com/v1}"

RUN_STAGE01="${RUN_STAGE01:-1}"
RUN_STAGE02="${RUN_STAGE02:-1}"
RUN_STAGE03="${RUN_STAGE03:-1}"
RUN_STAGE04="${RUN_STAGE04:-1}"
RUN_STAGE05="${RUN_STAGE05:-1}"
RUN_STAGE06="${RUN_STAGE06:-1}"
RUN_STAGE07="${RUN_STAGE07:-1}"
RUN_STAGE08="${RUN_STAGE08:-1}"
RUN_STAGE09="${RUN_STAGE09:-1}"

STAGE04_REUSE_INDEX="${STAGE04_REUSE_INDEX:-0}"
STAGE04_REUSE_OPENIE="${STAGE04_REUSE_OPENIE:-0}"
STAGE04_EMBEDDING_BATCH_SIZE="${STAGE04_EMBEDDING_BATCH_SIZE:-64}"
STAGE04_OPENIE_MAX_WORKERS="${STAGE04_OPENIE_MAX_WORKERS:-480}"
STAGE04_INCLUDE_TITLE="${STAGE04_INCLUDE_TITLE:-0}"
STAGE05_NUM_SAMPLES_PER_TYPE="${STAGE05_NUM_SAMPLES_PER_TYPE:-300}"
STAGE05_PROMPT_CHAR_THRESHOLD="${STAGE05_PROMPT_CHAR_THRESHOLD:-100000}"
STAGE05_SEED="${STAGE05_SEED:-42}"
STAGE05_CONTEXT_SEED="${STAGE05_CONTEXT_SEED:-0}"
STAGE05_HUB_SEED_RATIO="${STAGE05_HUB_SEED_RATIO:-0.8}"
STAGE05_TOP_K_RATIO="${STAGE05_TOP_K_RATIO:-0.05}"
STAGE05_CANDIDATE_POOL_SIZE="${STAGE05_CANDIDATE_POOL_SIZE:-30000}"
STAGE05_MAX_FACT_SCAN="${STAGE05_MAX_FACT_SCAN:-400000}"
STAGE05_MAX_SAMPLE_ATTEMPTS="${STAGE05_MAX_SAMPLE_ATTEMPTS:-150}"
STAGE05_MAX_TRIPLES_PER_ANCHOR="${STAGE05_MAX_TRIPLES_PER_ANCHOR:-30}"
STAGE06_BATCH_SIZE="${STAGE06_BATCH_SIZE:-4}"
STAGE06_MAX_RETRIES="${STAGE06_MAX_RETRIES:-3}"
STAGE07_PASS_SCORE="${STAGE07_PASS_SCORE:-2}"
STAGE07_MAX_PASSAGES="${STAGE07_MAX_PASSAGES:-12}"
STAGE07_MAX_CHARS_PER_PASSAGE="${STAGE07_MAX_CHARS_PER_PASSAGE:-1800}"
STAGE07_SAMPLE="${STAGE07_SAMPLE:-}"
STAGE07_RESUME="${STAGE07_RESUME:-1}"
STAGE07_PROGRESS_EVERY="${STAGE07_PROGRESS_EVERY:-10}"
STAGE08_EMBEDDING_BATCH_SIZE="${STAGE08_EMBEDDING_BATCH_SIZE:-64}"
STAGE08_QA_TOP_K="${STAGE08_QA_TOP_K:-5}"
STAGE08_RETRIEVAL_TOP_K="${STAGE08_RETRIEVAL_TOP_K:-5}"
STAGE08_LIMIT="${STAGE08_LIMIT:-}"
STAGE08_SAVE_QUERY_TRACES="${STAGE08_SAVE_QUERY_TRACES:-1}"
STAGE09_MAX_CONCURRENT="${STAGE09_MAX_CONCURRENT:-6}"
STAGE09_NUM_SAMPLES="${STAGE09_NUM_SAMPLES:-}"
STAGE09_DETAILED_OUTPUT="${STAGE09_DETAILED_OUTPUT:-0}"
STAGE09_SKIP_GENERATION_EVAL="${STAGE09_SKIP_GENERATION_EVAL:-0}"
STAGE09_SKIP_RETRIEVAL_EVAL="${STAGE09_SKIP_RETRIEVAL_EVAL:-0}"

require_api_key() {
  if [[ -z "${OPENAI_API_KEY:-}" && -z "${LLM_API_KEY:-}" ]]; then
    echo "OPENAI_API_KEY or LLM_API_KEY is required for stages 04, 06, 07, 08, and 09." >&2
    exit 1
  fi
  if [[ -z "${LLM_API_KEY:-}" ]]; then
    export LLM_API_KEY="$OPENAI_API_KEY"
  fi
  if [[ -z "${OPENAI_API_KEY:-}" ]]; then
    export OPENAI_API_KEY="$LLM_API_KEY"
  fi
}

run_stage() {
  local label="$1"
  shift
  echo
  echo "[$label] $*"
  "$@"
}

model_label() {
  local value="$1"
  echo "${value//\//_}"
}

validate_chunk_settings() {
  "$PYTHON" -c '
import json
import sys
from pathlib import Path

stats_path = Path(sys.argv[1])
corpus_path = Path(sys.argv[2])
expected_name = sys.argv[3]
if not stats_path.exists() or not corpus_path.exists():
    raise SystemExit("Missing corpus chunks or chunk statistics.")
stats = json.load(stats_path.open(encoding="utf-8"))
actual = (stats.get("chunk_token_size"), stats.get("chunk_overlap_token_size"))
if actual != (256, 32):
    raise SystemExit(f"Expected chunk settings 256/32, got {actual[0]}/{actual[1]}")
if stats.get("corpus_name") != expected_name:
    actual_name = stats.get("corpus_name")
    raise SystemExit(f"Expected corpus_name={expected_name!r}, got {actual_name!r}")
rows = json.load(corpus_path.open(encoding="utf-8"))
print(json.dumps({"corpus_name": expected_name, "chunks": len(rows), "chunk_settings": "256/32"}, indent=2))
' "$CORPUS_STATS_JSON" "$CORPUS_JSON" "$CORPUS_NAME"
}

validate_evidence_counts() {
  "$PYTHON" -c '
import json
import sys
from pathlib import Path

evidence_dir = Path(sys.argv[1])
expected = int(sys.argv[2])
counts = {}
for name in ("fact_retrieval_evidence.jsonl", "complex_reasoning_evidence.jsonl"):
    path = evidence_dir / name
    if not path.exists():
        raise SystemExit(f"Missing evidence file: {path}")
    count = sum(1 for line in path.open(encoding="utf-8") if line.strip())
    counts[name] = count
    if count != expected:
        raise SystemExit(f"Expected {expected} rows in {path}, got {count}")
print(json.dumps({"evidence_counts": counts}, indent=2))
' "$EVIDENCE_DIR" "$STAGE05_NUM_SAMPLES_PER_TYPE"
}

validate_question_counts() {
  "$PYTHON" -c '
import json
import sys
from collections import Counter
from pathlib import Path

path = Path(sys.argv[1])
expected = int(sys.argv[2])
rows = json.load(path.open(encoding="utf-8"))
counts = Counter(str(row.get("question_type", "")) for row in rows if isinstance(row, dict))
for question_type in ("Fact Retrieval", "Complex Reasoning"):
    if counts.get(question_type, 0) != expected:
        raise SystemExit(f"Expected {expected} {question_type} questions, got {counts.get(question_type, 0)}")
print(json.dumps({"question_counts": dict(counts), "total": len(rows)}, indent=2))
' "$QUESTIONS_JSON" "$STAGE05_NUM_SAMPLES_PER_TYPE"
}

if [[ "$RUN_STAGE01" == "1" ]]; then
  run_stage "stage01" "$PYTHON" 01_struct_json.py \
    --input-dir "$INPUT_DIR" \
    --output-dir "$STRUCT_JSON_DIR"
fi

if [[ "$RUN_STAGE02" == "1" ]]; then
  run_stage "stage02" "$PYTHON" 02_text_only.py \
    --input-dir "$STRUCT_JSON_DIR" \
    --output-dir "$TEXT_ONLY_DIR"
fi

if [[ "$RUN_STAGE03" == "1" ]]; then
  run_stage "stage03" "$PYTHON" 03_chunk_corpus.py \
    --input-dir "$TEXT_ONLY_DIR" \
    --output-json "$CORPUS_JSON" \
    --provenance-json "$CORPUS_PROVENANCE_JSON" \
    --stats-json "$CORPUS_STATS_JSON" \
    --corpus-name "$CORPUS_NAME"
fi

validate_chunk_settings

MODEL_LABEL="$(model_label "$MODEL_NAME")"
EMBED_LABEL="$(model_label "$EMBED_MODEL")"
HIPPORAG_WORKING_DIR="$HIPPORAG_BASE_DIR/$CORPUS_NAME/${MODEL_LABEL}_${EMBED_LABEL}"
OPENIE_JSON="$HIPPORAG_BASE_DIR/$CORPUS_NAME/openie_results_ner_${MODEL_LABEL}.json"

if [[ "$RUN_STAGE04" == "1" ]]; then
  require_api_key
  export HIPPORAG_OPENIE_MAX_WORKERS="$STAGE04_OPENIE_MAX_WORKERS"
  stage04_args=(
    --corpus-json "$CORPUS_JSON"
    --base-dir "$HIPPORAG_BASE_DIR"
    --corpus-name "$CORPUS_NAME"
    --model-name "$MODEL_NAME"
    --embed-model "$EMBED_MODEL"
    --base-url "$BASE_URL"
    --embedding-batch-size "$STAGE04_EMBEDDING_BATCH_SIZE"
  )
  if [[ "$STAGE04_REUSE_INDEX" == "1" ]]; then
    stage04_args+=(--reuse-index)
  fi
  if [[ "$STAGE04_REUSE_OPENIE" == "1" ]]; then
    stage04_args+=(--reuse-openie)
  fi
  if [[ "$STAGE04_INCLUDE_TITLE" == "1" ]]; then
    stage04_args+=(--include-title)
  else
    stage04_args+=(--no-include-title)
  fi
  run_stage "stage04" "$PYTHON" 04_build_hipporag_index.py "${stage04_args[@]}"
fi

if [[ "$RUN_STAGE05" == "1" ]]; then
  run_stage "stage05" "$PYTHON" 05_sample_evidence.py \
    --graph-path "$HIPPORAG_WORKING_DIR/graph.pickle" \
    --fact-parquet "$HIPPORAG_WORKING_DIR/fact_embeddings/vdb_fact.parquet" \
    --openie-json "$OPENIE_JSON" \
    --passage-provenance-json "$CORPUS_PROVENANCE_JSON" \
    --output-dir "$EVIDENCE_DIR" \
    --num-samples-per-type "$STAGE05_NUM_SAMPLES_PER_TYPE" \
    --prompt-char-threshold "$STAGE05_PROMPT_CHAR_THRESHOLD" \
    --seed "$STAGE05_SEED" \
    --context-seed "$STAGE05_CONTEXT_SEED" \
    --hub-seed-ratio "$STAGE05_HUB_SEED_RATIO" \
    --top-k-ratio "$STAGE05_TOP_K_RATIO" \
    --candidate-pool-size "$STAGE05_CANDIDATE_POOL_SIZE" \
    --max-fact-scan "$STAGE05_MAX_FACT_SCAN" \
    --max-sample-attempts "$STAGE05_MAX_SAMPLE_ATTEMPTS" \
    --max-triples-per-anchor "$STAGE05_MAX_TRIPLES_PER_ANCHOR"
  validate_evidence_counts
fi

if [[ "$RUN_STAGE06" == "1" ]]; then
  require_api_key
  run_stage "stage06" "$PYTHON" 06_generate_questions.py \
    --input-jsonl "$EVIDENCE_DIR/fact_retrieval_evidence.jsonl" \
    --input-jsonl "$EVIDENCE_DIR/complex_reasoning_evidence.jsonl" \
    --output-json "$QUESTIONS_JSON" \
    --output-parquet "$QUESTIONS_PARQUET" \
    --stats-json "$QUESTIONS_STATS_JSON" \
    --source-label "$CORPUS_NAME" \
    --id-prefix "$RUN_NAME" \
    --model-name "$MODEL_NAME" \
    --base-url "$BASE_URL" \
    --batch-size "$STAGE06_BATCH_SIZE" \
    --max-retries "$STAGE06_MAX_RETRIES" \
    --no-include-auxiliary-context
  validate_question_counts
fi

if [[ "$RUN_STAGE07" == "1" ]]; then
  require_api_key
  stage07_args=(
    --questions_json "$QUESTIONS_JSON"
    --corpus_json "$CORPUS_JSON"
    --judgments_jsonl "$JUDGMENTS_JSONL"
    --checked_json "$CHECKED_JSON"
    --checked_parquet "$CHECKED_PARQUET"
    --flagged_json "$FLAGGED_JSON"
    --summary_json "$CHECK_SUMMARY_JSON"
    --base_url "$BASE_URL"
    --model_name "$MODEL_NAME"
    --pass_score "$STAGE07_PASS_SCORE"
    --max_passages "$STAGE07_MAX_PASSAGES"
    --max_chars_per_passage "$STAGE07_MAX_CHARS_PER_PASSAGE"
    --progress_every "$STAGE07_PROGRESS_EVERY"
  )
  if [[ -n "$STAGE07_SAMPLE" ]]; then
    stage07_args+=(--sample "$STAGE07_SAMPLE")
  fi
  if [[ "$STAGE07_RESUME" == "1" ]]; then
    stage07_args+=(--resume)
  fi
  run_stage "stage07" "$PYTHON" 07_check_correct_questions.py "${stage07_args[@]}"
fi

if [[ "$RUN_STAGE08" == "1" ]]; then
  require_api_key
  stage08_args=(
    --corpus-json "$CORPUS_JSON"
    --questions-json "$CHECKED_JSON"
    --base-dir "$HIPPORAG_BASE_DIR"
    --output-json "$PREDICTIONS_JSON"
    --query-trace-json "$QUERY_TRACES_JSON"
    --corpus-name "$CORPUS_NAME"
    --model-name "$MODEL_NAME"
    --embed-model "$EMBED_MODEL"
    --base-url "$BASE_URL"
    --embedding-batch-size "$STAGE08_EMBEDDING_BATCH_SIZE"
    --qa-top-k "$STAGE08_QA_TOP_K"
    --retrieval-top-k "$STAGE08_RETRIEVAL_TOP_K"
  )
  if [[ -n "$STAGE08_LIMIT" ]]; then
    stage08_args+=(--limit "$STAGE08_LIMIT")
  fi
  if [[ "$STAGE08_SAVE_QUERY_TRACES" == "1" ]]; then
    stage08_args+=(--save-query-traces)
  fi
  run_stage "stage08" "$PYTHON" 08_run_hipporag_qa.py "${stage08_args[@]}"
fi

if [[ "$RUN_STAGE09" == "1" ]]; then
  require_api_key
  stage09_args=(
    --predictions-json "$PREDICTIONS_JSON"
    --generation-output-json "$GENERATION_EVAL_JSON"
    --retrieval-output-json "$RETRIEVAL_EVAL_JSON"
    --model-name "$MODEL_NAME"
    --embedding-model "$EMBED_MODEL"
    --base-url "$BASE_URL"
    --max-concurrent "$STAGE09_MAX_CONCURRENT"
  )
  if [[ -n "$STAGE09_NUM_SAMPLES" ]]; then
    stage09_args+=(--num-samples "$STAGE09_NUM_SAMPLES")
  fi
  if [[ "$STAGE09_DETAILED_OUTPUT" == "1" ]]; then
    stage09_args+=(--detailed-output)
  fi
  if [[ "$STAGE09_SKIP_GENERATION_EVAL" == "1" ]]; then
    stage09_args+=(--skip-generation-eval)
  fi
  if [[ "$STAGE09_SKIP_RETRIEVAL_EVAL" == "1" ]]; then
    stage09_args+=(--skip-retrieval-eval)
  fi
  run_stage "stage09" "$PYTHON" 09_evaluate_predictions.py "${stage09_args[@]}"
fi

echo
echo "pipeline complete."
echo "corpus: $CORPUS_NAME"
echo "run directory: $RUN_DIR"
