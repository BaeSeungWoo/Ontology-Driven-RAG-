"use client";

import { Fragment, createContext, useContext, useEffect, useRef, useState } from "react";
import axios from "axios";
import api, { setApiFactory, type FactoryId } from "@/services/api";
import type { LlmModel } from "@/constants/llmOptions";
import type { PersonaType } from "@/constants/personaOptions";

const machineStorageKey = (factoryId: FactoryId) => `ontology-rag:last-machine:${factoryId}`;

function readLastMachine(factoryId: FactoryId) {
  try {
    return window.localStorage.getItem(machineStorageKey(factoryId));
  } catch {
    return null;
  }
}

export type Machine = {
  machine_code: string;
  machine_name: string;
  machine_controller: string;
  machine_ver: string;
  can_select: boolean;
  has_documents: boolean;
  readiness: "unchecked" | "no_documents" | "no_search_data" | "check_failed" | "partial" | "ready";
  searchable_document_count: number;
  document_count: number;
  has_ladder: boolean;
  has_electrical: boolean;
  has_threeway?: boolean;
};

// 사용자가 등록한 테스트 데이터 목록. 실제 검색 가능 여부는 장비 선택 후 확인한다.
const testMachineCodes: Record<string, string[]> = {
  yunam: ["M005", "M006", "M007", "M008", "M009", "M021", "M022", "M044", "M045", "M046"],
  yulkok: ["M001", "M002", "M003", "M004", "M005"],
  poongsan: ["M001", "M002", "M003", "M004", "M005"],
};

function sortMachines(machines: Machine[], factoryId: FactoryId) {
  const testCodes = testMachineCodes[factoryId] ?? [];
  return [...machines].sort((a, b) =>
    Number(testCodes.includes(b.machine_code)) - Number(testCodes.includes(a.machine_code)) ||
    Number(b.can_select) - Number(a.can_select) || a.machine_code.localeCompare(b.machine_code, undefined, { numeric: true }));
}

const MachineContext = createContext<{
  factories: { id: string; name: string }[];
  factoryId: FactoryId;
  setFactoryId: (factory: FactoryId) => void;
  executionMachineCode?: string;
  personaType: PersonaType;
  setPersonaType: (persona: PersonaType) => void;
  machines: Machine[];
  llmModel: LlmModel;
  setLlmModel: (model: LlmModel) => void;
  machineCode?: string;
  setMachineCode: (code: string | undefined) => void;
  selectMachine: (code: string) => void;
  status: "loading" | "ready" | "error";
  selectionStatus: "idle" | "loading" | "ready" | "error";
  selectionError: string;
  refreshMachines: () => void;
} | null>(null);

export default function MachineProvider({ children }: { children: React.ReactNode }) {
  const [factoryId, setFactory] = useState<FactoryId>("");
  const [factories, setFactories] = useState<{ id: string; name: string }[]>([]);
  const [personaType, setPersona] = useState<PersonaType>("operator");

  const [loadedFactory, setLoadedFactory] = useState<FactoryId>();
  const [llmModel, setLlmModel] = useState<LlmModel>("vllm_config");
  const [loadedModel, setLoadedModel] = useState<LlmModel>();
  const [machines, setMachines] = useState<Machine[]>([]);
  const [machineCode, setMachineCode] = useState<string>();
  const [status, setStatus] = useState<"loading" | "ready" | "error">("loading");
  const [revision, setRevision] = useState(0);
  const [loadedRevision, setLoadedRevision] = useState(-1);
  const [selection, setSelection] = useState<{ key: string; status: "ready" | "error"; error: string }>();
  const selectionKey = `${factoryId}:${llmModel}:${machineCode}:${revision}`;
  const initialized = useRef(false);

  const setFactoryId = (factory: FactoryId) => {
    if (factory === factoryId) return;
    setApiFactory(factory);
    setPersona("operator");
    initialized.current = false;
    setMachineCode(undefined);
    setMachines([]);
    setStatus("loading");
    setFactory(factory);
  };

  const setPersonaType = (persona: PersonaType) => {
    setPersona(persona);
  };

  const selectMachine = (code: string) => {
    setMachineCode(code);
    try {
      window.localStorage.setItem(machineStorageKey(factoryId), code);
    } catch {
      // 장비 선택은 브라우저에 저장할 수 없어도 적용한다.
    }
  };

  useEffect(() => {
    const controller = new AbortController();
    if (!factoryId) {
      api.get<{id: string; name: string}[]>("/api/prompts/factories", { signal: controller.signal }).then(({data}) => {
        if (controller.signal.aborted) return;
        setApiFactory(data[0].id);
        setFactories(data);
        setFactory(data[0].id);
      }).catch(() => { if (!controller.signal.aborted) setStatus("error"); });
      return () => controller.abort();
    }
    api.get<Machine[]>("/api/prompts/machines", { signal: controller.signal, headers: { "X-Factory-Id": factoryId }, params: { llm_model: llmModel } }).then(({ data }) => {
      if (controller.signal.aborted) return;
      const sortedMachines = sortMachines(data, factoryId);
      if (!initialized.current) {
        const saved = readLastMachine(factoryId);
        const remembered = sortedMachines.find(machine => machine.machine_code === saved && machine.can_select)?.machine_code;
        const initial = sortedMachines.find(machine => machine.can_select)?.machine_code;
        setMachineCode(remembered ?? initial);
      }
      initialized.current = true;
      setMachines(sortedMachines);
      setLoadedModel(llmModel);
      setLoadedFactory(factoryId);
      setLoadedRevision(revision);
      setStatus("ready");
    }).catch(() => {
      if (!controller.signal.aborted) setStatus("error");
    });
    return () => controller.abort();
  }, [revision, llmModel, factoryId]);

  useEffect(() => {
    if (!machineCode || loadedFactory !== factoryId || loadedModel !== llmModel
      || loadedRevision !== revision || status !== "ready") return;
    const controller = new AbortController();
    const updateMachine = (machine: Machine) => setMachines(previous => sortMachines(previous.map(
      item => item.machine_code === machine.machine_code ? machine : item), factoryId));
    api.get<Machine>(`/api/prompts/machines/${encodeURIComponent(machineCode)}/readiness`, {
      signal: controller.signal, headers: { "X-Factory-Id": factoryId }, params: { llm_model: llmModel },
    }).then(({ data }) => {
      if (controller.signal.aborted) return;
      updateMachine(data);
      setSelection({ key: selectionKey, status: "ready", error: "" });
    }).catch(error => {
      if (controller.signal.aborted) return;
      const detail = axios.isAxiosError(error) ? error.response?.data?.detail : undefined;
      if (detail?.machine) updateMachine(detail.machine);
      if (axios.isAxiosError(error) && error.response?.status === 404 && detail?.machine_code === machineCode) {
        setMachines(previous => previous.filter(item => item.machine_code !== machineCode));
      }
      setSelection({ key: selectionKey, status: "error", error: typeof detail === "string" ? detail
        : detail?.message ?? "선택한 장비의 데이터를 확인하지 못했습니다. 다시 시도해 주세요." });
    });
    return () => controller.abort();
  }, [machineCode, factoryId, llmModel, loadedFactory, loadedModel, loadedRevision, revision, status, selectionKey]);

  useEffect(() => {
    const refresh = () => setRevision(value => value + 1);
    window.addEventListener("focus", refresh);
    return () => window.removeEventListener("focus", refresh);
  }, []);

  if (!factoryId) return status === "error"
    ? <button onClick={() => setRevision(value => value + 1)}>공장 목록 다시 불러오기</button>
    : <p>공장 목록을 불러오는 중입니다.</p>;
  return <MachineContext.Provider value={{ factories, factoryId, setFactoryId, executionMachineCode: machineCode, personaType, setPersonaType, machines, machineCode, setMachineCode, selectMachine, llmModel, setLlmModel, status: (loadedModel !== llmModel || loadedFactory !== factoryId) && status !== "error" ? "loading" : status,
    selectionStatus: !machineCode ? "idle" : selection?.key === selectionKey ? selection.status : "loading",
    selectionError: selection?.key === selectionKey ? selection.error : "",
    refreshMachines: () => {
      if (status === "error") setStatus("loading");
      setRevision(value => value + 1);
    } }}><Fragment key={factoryId}>{children}</Fragment></MachineContext.Provider>;
}

export function useMachine() {
  const context = useContext(MachineContext);
  if (!context) throw new Error("MachineProvider is required");
  return context;
}
