"use client";

import type { MachineInfo } from "@/types/prompt";
import styles from "./promptSetting.module.css";

const documentGroups = [
  ["manual", "장비 관련 매뉴얼"],
  ["controller", "컨트롤러 관련 매뉴얼"],
  ["electrical", "전기도면/회로도"],
  ["ladder", "LADDER 정보"],
  ["etc", "기타"],
] as const;

type MachineInfoPanelProps = {
  machineCode: string | null;
  machineInfo: MachineInfo | null;
};

export default function MachineInfoPanel({
  machineCode,
  machineInfo,
}: MachineInfoPanelProps) {
  const machineName = machineInfo?.machine_name ?? (machineCode === "ALL" ? "전체 장비" : "장비 미확인");
  const machineCodeText = machineCode ?? "-";
  const machineSpec = machineInfo
    ? `${machineInfo.machine_maker} / ${machineInfo.machine_ver} / ${machineInfo.machine_controller}`
    : "-";
  const groups = documentGroups.map(([kind, label]) => ({
    kind,
    label,
    documents: machineInfo?.document?.[kind] ?? [],
  })).filter(({ documents }) => documents.length > 0);

  return (
    <section className={styles.machineInfoBox} aria-label="장비 정보">
      <p className={styles.machineInfoHeading}>장비 정보</p>
      <dl className={styles.machineInfoList}>
        <div className={styles.machineInfoRow}>
          <dt>장비명</dt>
          <dd>{machineName}</dd>
        </div>
        <div className={styles.machineInfoRow}>
          <dt>장비코드</dt>
          <dd>{machineCodeText}</dd>
        </div>
        <div className={styles.machineInfoRow}>
          <dt>제조사/버전/컨트롤러</dt>
          <dd>{machineSpec}</dd>
        </div>
        <div className={`${styles.machineInfoRow} ${styles.machineReferencesRow}`}>
          <dt>참조문서</dt>
          <dd>
            {groups.length > 0 ? (
              <div className={styles.machineDocumentGroups}>
                {groups.map(({ kind, label, documents }) => (
                  <div key={kind}>
                    <h3 className={styles.machineDocumentHeading}>{label}</h3>
                    <ul className={styles.machineDocumentList} aria-label={label}>
                      {documents.map((document) => {
                        const name = typeof document === "string" ? document : document.filename;
                        return <li key={name}>{name}</li>;
                      })}
                    </ul>
                  </div>
                ))}
              </div>
            ) : (
              "-"
            )}
          </dd>
        </div>
      </dl>
    </section>
  );
}
