"use client";

import { useEffect, useId, useRef, useState } from "react";
import { Check, ChevronDown, CircleAlert } from "lucide-react";
import { useMachine } from "@/components/machineProvider";
import styles from "./machineSelect.module.css";

// 사용자가 등록한 테스트 데이터 목록. 실제 검색 가능 여부는 장비 선택 후 확인한다.
const testMachineCodes: Record<string, string[]> = {
  yunam: ["M006", "M007", "M008", "M009", "M021", "M022", "M044", "M045", "M046"],
  yulkok: ["M001", "M002", "M003", "M004", "M005"],
  poongsan: ["M001", "M002", "M003", "M004", "M005"],
};

export default function MachineSelect({ value, onChange, disabled = false }: {
  value?: string;
  onChange: (code: string) => void;
  disabled?: boolean;
}) {
  const { factoryId, machines, status, refreshMachines } = useMachine();
  const testCodes = testMachineCodes[factoryId] ?? [];

  const [isOpen, setIsOpen] = useState(false);
  const controlRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const listId = useId();

  useEffect(() => {
    if (!isOpen) return;
    const list = listRef.current;
    (list?.querySelector<HTMLButtonElement>("button:not(:disabled)") ?? list)?.focus();
    const onPointerDown = (event: PointerEvent) => {
      if (!controlRef.current?.contains(event.target as Node)) setIsOpen(false);
    };
    document.addEventListener("pointerdown", onPointerDown);
    return () => document.removeEventListener("pointerdown", onPointerDown);
  }, [isOpen]);

  const selected = machines.find(machine => machine.machine_code === value);
  const isUnready = (machine: typeof machines[number]) => !machine.can_select;
  const readinessLabel = (machine: typeof machines[number]) => machine.readiness === "no_documents" ? "준비 중 · 매뉴얼 미등록"
    : machine.readiness === "check_failed" ? "준비 상태 확인 실패" : "준비 중 · 검색 데이터 미구축";
  const sortedMachines = [...machines].sort((a, b) =>
    Number(testCodes.includes(b.machine_code)) - Number(testCodes.includes(a.machine_code)) ||
    Number(b.can_select) - Number(a.can_select) || a.machine_code.localeCompare(b.machine_code, undefined, { numeric: true }));
  const placeholder = status === "loading" ? "장비 목록 불러오는 중"
    : status === "error" ? "장비 목록 조회 실패"
    : value === "ALL" ? "전체 장비" : value && !selected ? `${value} · 미등록 장비`
    : machines.length === 0 ? "등록된 장비 없음" : "장비 선택";

  return (
    <div ref={controlRef} className={styles.control}
      onBlur={event => {
        if (!event.currentTarget.contains(event.relatedTarget)) setIsOpen(false);
      }}
      onKeyDown={event => {
        if (event.key === "Escape" && isOpen) {
          event.preventDefault();
          setIsOpen(false);
          triggerRef.current?.focus();
        }
      }}
    >
      <button ref={triggerRef} type="button" className={styles.trigger}
        aria-label="장비 목록" aria-haspopup="listbox" aria-expanded={isOpen}
        aria-controls={isOpen ? listId : undefined}
        disabled={disabled || status !== "ready" || machines.length === 0}
        onClick={() => {
          if (!isOpen) refreshMachines();
          setIsOpen(open => !open);
        }}
        onKeyDown={event => {
          if (event.key === "ArrowDown" || event.key === "ArrowUp") {
            event.preventDefault();
            if (!isOpen) refreshMachines();
            setIsOpen(true);
          }
        }}
      >
        <span aria-hidden="true" className={`${styles.dot} ${selected && isUnready(selected) ? styles.unreadyDot : selected?.can_select ? styles.assigned : ""}`} />
        <strong>{status === "ready" ? selected?.machine_name ?? placeholder : placeholder}</strong>
        {status === "ready" && selected && <span className={styles.spec}>{selected.machine_controller} {selected.machine_ver}</span>}
        <ChevronDown aria-hidden="true" size={13} className={styles.chevron} />
      </button>
      {isOpen && (
        <div className={styles.panel}>
          <div className={styles.heading}><strong>장비 목록</strong><span>{machines.length}대</span></div>
          <p id={`${listId}-guide`} className={styles.guide}>장비를 선택하면 해당 장비의 매뉴얼을 확인합니다. 장비를 변경하면 새 대화를 시작합니다.</p>
          <div ref={listRef} id={listId} role="listbox" aria-label="장비" aria-describedby={`${listId}-guide`}
            tabIndex={-1} className={styles.list}
            onKeyDown={event => {
              if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
              event.preventDefault();
              const options = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>("button:not(:disabled)"));
              const current = options.indexOf(document.activeElement as HTMLButtonElement);
              const index = event.key === "Home" ? 0 : event.key === "End" ? options.length - 1
                : event.key === "ArrowDown" ? Math.min(current + 1, options.length - 1) : Math.max(current - 1, 0);
              options[index]?.focus();
            }}
          >
            {sortedMachines.map(machine => (
              <button type="button" role="option" key={machine.machine_code}
                aria-selected={machine.machine_code === value} disabled={disabled || !machine.can_select}
                className={`${styles.option} ${isUnready(machine) ? styles.unready : ""}`}
                title={isUnready(machine) ? `${readinessLabel(machine)} · 선택 및 채팅을 사용할 수 없습니다.` : undefined}
                onClick={() => {
                  onChange(machine.machine_code);
                  setIsOpen(false); triggerRef.current?.focus();
                }}
              >
                <span aria-hidden="true" className={`${styles.dot} ${isUnready(machine) ? styles.unreadyDot : machine.machine_code === value ? styles.assigned : ""}`} />
                <span className={styles.machineText}>
                  <strong>{machine.machine_name}</strong>
                  <span>{machine.machine_controller} {machine.machine_ver}</span>
                  {isUnready(machine) && <span className={styles.readiness}>{readinessLabel(machine)}</span>}
                </span>
                {isUnready(machine) ? <CircleAlert size={16} aria-hidden="true" />
                  : machine.machine_code === value && <Check size={16} aria-hidden="true" />}
              </button>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
