"use client";

import { useEffect, useId, useRef, useState } from "react";
import { Check, ChevronDown, CircleAlert, Search } from "lucide-react";
import { useMachine } from "@/components/machineProvider";
import styles from "./machineSelect.module.css";

export default function MachineSelect({ value, onChange, disabled = false }: {
  value?: string;
  onChange: (code: string) => void;
  disabled?: boolean;
}) {
  const { machines, status, refreshMachines } = useMachine();

  const [isOpen, setIsOpen] = useState(false);
  const [search, setSearch] = useState("");
  const controlRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const listId = useId();

  useEffect(() => {
    if (!isOpen) return;
    searchRef.current?.focus();
    const onPointerDown = (event: PointerEvent) => {
      if (!controlRef.current?.contains(event.target as Node)) setIsOpen(false);
    };
    document.addEventListener("pointerdown", onPointerDown);
    return () => document.removeEventListener("pointerdown", onPointerDown);
  }, [isOpen]);

  const query = search.trim().toLowerCase();
  const visibleMachines = machines.filter(machine => machine.machine_code.toLowerCase().includes(query)
    || machine.machine_name.toLowerCase().includes(query))
    .sort((a, b) => a.machine_code.localeCompare(b.machine_code, undefined, { numeric: true }));
  const selected = machines.find(machine => machine.machine_code === value);
  const isUnready = (machine: typeof machines[number]) => !machine.can_select;
  const readinessLabel = (machine: typeof machines[number]) => machine.readiness === "no_documents" ? "준비 중 · 매뉴얼 미등록"
    : machine.readiness === "check_failed" ? "준비 상태 확인 실패" : "준비 중 · 검색 데이터 미구축";
  const placeholder = status === "loading" ? "장비 목록 불러오는 중"
    : status === "error" ? "장비 목록 조회 실패"
    : value === "ALL" ? "전체 장비" : value && !selected ? `${value} · 미등록 장비`
    : machines.length === 0 ? "등록된 장비 없음" : "장비 선택";

  function openPicker() {
    if (isOpen) return;
    setSearch("");
    refreshMachines();
    setIsOpen(true);
  }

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
        aria-label="장비 목록" aria-haspopup="dialog" aria-expanded={isOpen}
        aria-controls={isOpen ? `${listId}-panel` : undefined}
        disabled={disabled || status !== "ready" || machines.length === 0}
        onClick={() => {
          if (isOpen) setIsOpen(false);
          else openPicker();
        }}
        onKeyDown={event => {
          if (event.key === "ArrowDown" || event.key === "ArrowUp") {
            event.preventDefault();
            openPicker();
          }
        }}
      >
        <span aria-hidden="true" className={`${styles.dot} ${selected && isUnready(selected) ? styles.unreadyDot : selected?.can_select ? styles.assigned : ""}`} />
        <strong>{status === "ready" ? selected?.machine_name ?? placeholder : placeholder}</strong>
        {status === "ready" && selected && <span className={styles.spec}>{selected.machine_controller} {selected.machine_ver}</span>}
        <ChevronDown aria-hidden="true" size={13} className={styles.chevron} />
      </button>
      {isOpen && (
        <div className={styles.panel} id={`${listId}-panel`} role="dialog" aria-labelledby={`${listId}-title`}>
          <div className={styles.heading}>
            <strong id={`${listId}-title`}>장비 목록</strong>
            <span aria-live="polite">{query ? `${visibleMachines.length}/${machines.length}대` : `${machines.length}대`}</span>
          </div>
          <p id={`${listId}-guide`} className={styles.guide}>장비를 선택하면 해당 장비의 매뉴얼을 확인합니다. 장비를 변경하면 새 대화를 시작합니다.</p>
          <div className={styles.search}>
            <Search size={15} aria-hidden="true" />
            <input ref={searchRef} type="search" aria-label="장비 검색" aria-controls={listId}
              placeholder="M코드 또는 장비명" value={search}
              onChange={event => {
                setSearch(event.target.value);
                if (listRef.current) listRef.current.scrollTop = 0;
              }}
              onKeyDown={event => {
                if (event.key !== "ArrowDown") return;
                const first = listRef.current?.querySelector<HTMLButtonElement>("button:not(:disabled)");
                if (first) {
                  event.preventDefault();
                  first.focus();
                }
              }}
            />
          </div>
          <div ref={listRef} id={listId} role="listbox" aria-label="장비" aria-describedby={`${listId}-guide`}
            tabIndex={-1} className={styles.list}
            onKeyDown={event => {
              if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
              event.preventDefault();
              const options = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>("button:not(:disabled)"));
              const current = options.indexOf(document.activeElement as HTMLButtonElement);
              if (event.key === "ArrowUp" && current === 0) {
                searchRef.current?.focus();
                return;
              }
              const index = event.key === "Home" ? 0 : event.key === "End" ? options.length - 1
                : event.key === "ArrowDown" ? Math.min(current + 1, options.length - 1) : Math.max(current - 1, 0);
              options[index]?.focus();
            }}
          >
            {visibleMachines.map(machine => (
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
                  <span>{machine.machine_code} · {machine.machine_controller} {machine.machine_ver}</span>
                  {isUnready(machine) && <span className={styles.readiness}>{readinessLabel(machine)}</span>}
                </span>
                {isUnready(machine) ? <CircleAlert size={16} aria-hidden="true" />
                  : machine.machine_code === value && <Check size={16} aria-hidden="true" />}
              </button>
            ))}
          </div>
          {visibleMachines.length === 0 && <p className={styles.empty}>일치하는 장비가 없습니다.</p>}
        </div>
      )}
    </div>
  );
}
