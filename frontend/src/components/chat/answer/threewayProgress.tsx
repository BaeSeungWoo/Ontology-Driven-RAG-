import { useEffect, useState } from "react";
import { Check, ChevronRight, CircleAlert } from "lucide-react";
import type { ChatMetadata } from "@/types/chatApi";
import styles from "./threewayProgress.module.css";

const LOADING_MESSAGE = "답변에 필요한 자료를 불러오는 중입니다. 잠시만 기다려주세요.";

function duration(ms: number) {
  const seconds = Math.max(0, ms / 1000);
  return seconds < 60 ? `${seconds.toFixed(1)}초` : `${Math.floor(seconds / 60)}분 ${Math.floor(seconds % 60)}초`;
}

function isElapsed(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value) && value >= 0;
}

export default function ThreewayProgress({ metadata, isGenerating, failed }: {
  metadata?: ChatMetadata;
  isGenerating: boolean;
  failed: boolean;
}) {
  const steps = metadata?.progress_history?.filter(step => step.stage && isElapsed(step.elapsed_ms)) ?? [];
  const last = steps.at(-1);
  const measuredElapsed = isElapsed(metadata?.elapsed_ms) ? metadata.elapsed_ms : undefined;
  const serverElapsed = Math.max(measuredElapsed ?? 0, last?.elapsed_ms ?? 0);
  const [liveElapsed, setLiveElapsed] = useState(serverElapsed);

  useEffect(() => {
    if (!isGenerating) return;
    const receivedAt = performance.now();
    const timer = window.setInterval(() => {
      const estimate = serverElapsed + performance.now() - receivedAt;
      setLiveElapsed(previous => Math.max(previous, estimate));
    }, 250);
    return () => window.clearInterval(timer);
  }, [isGenerating, serverElapsed]);

  if (!isGenerating && !steps.length) return null;

  const elapsed = isGenerating ? Math.max(serverElapsed, liveElapsed) : measuredElapsed;
  const current = metadata?.threeway_phase === "loading_index"
    ? LOADING_MESSAGE
    : last?.message ?? "질문 처리 준비 중";
  const timeline = steps.length > 0 && (
    <ol className={styles.steps} aria-label="답변 처리 단계">
      {steps.map((step, index) => {
        const currentStep = isGenerating && index === steps.length - 1;
        const interrupted = failed && index === steps.length - 1;
        const end = steps[index + 1]?.elapsed_ms ?? elapsed;
        const state = currentStep ? "current" : interrupted ? "interrupted" : "done";
        return (
          <li key={`${step.stage}-${index}`} data-state={state} aria-current={currentStep ? "step" : undefined}>
            <span className={styles.marker} aria-hidden="true">
              {currentStep ? <span className={styles.spinner} /> : interrupted ? <CircleAlert size={14} /> : <Check size={14} />}
            </span>
            <span>{currentStep ? current : step.message}{interrupted && <small className={styles.interrupted}>중단</small>}</span>
            {end !== undefined && <span className={styles.duration}>{duration(end - (step.elapsed_ms ?? 0))}</span>}
          </li>
        );
      })}
    </ol>
  );

  if (isGenerating) {
    return (
      <section className={styles.panel} aria-label="답변 진행 상황">
        <div className={styles.heading}>
          <strong>답변 진행 상황</strong>
          <span className={styles.duration}>경과 {duration(elapsed ?? 0)}</span>
        </div>
        <p className={steps.length ? styles.visuallyHidden : styles.waiting} role="status">{current}</p>
        {timeline}
      </section>
    );
  }

  return (
    <details className={styles.panel}>
      <summary className={styles.heading}>
        <ChevronRight className={styles.disclosure} size={16} aria-hidden="true" />
        <strong>답변 진행 상황</strong>
        {elapsed !== undefined && <span className={styles.duration}>총 {duration(elapsed)}</span>}
      </summary>
      {timeline}
    </details>
  );
}
