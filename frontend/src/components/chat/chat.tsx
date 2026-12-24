"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Image from "next/image";
import { ChartNoAxesCombined, Check, Cpu, HardHat, Info, Wrench } from "lucide-react";
import Answer from "./answer/answer";
import RecommendedQuestions from "./answer/recommendedQuestions";
import RecommendationPopover from "./question/recommendationPopover";
import Citation from "./citation/citation";
import { usePdfDocument } from "./figureExplanationProvider";
import History from "./history/history";
import ResizableChatLayout from "./resizableChatLayout";
import type { HistoryItem } from "./history/historyCard";
import PromptSetting from "./promptSetting/promptSetting";
import FactorySelect from "./promptSetting/factorySelect";
import {
  isOperatorRagMode,
  LLM_MODEL_OPTIONS,
  LLM_MODE_OPTIONS,
  type LlmModel,
  type LlmMode,
} from "@/constants/llmOptions";
import { PERSONA_OPTIONS, PERSONA_VISIBILITY, VISIBLE_PERSONA_OPTIONS, type PersonaType } from "@/constants/personaOptions";
import Question, { type QuestionPayload } from "./question/question";
import { useChat } from "@/hooks/useChat";
import AppHeader from "@/components/navigation/appHeader";
import {
  type SelectedCitation,
} from "./citation/citationUtils";
import styles from "./chat.module.css";
import personaStyles from "./persona.module.css";
import { useMachine } from "@/components/machineProvider";
import { supportsRagPresets } from "@/services/promptApi";

type HistorySessionMeta = Pick<
  HistoryItem,
  "questioner" | "llmModel" | "llmMode" | "promptNo" | "promptName" | "personaType" | "targetMessageId" | "machineCode"
>;

const PERSONA_CARDS = {
  operator: { icon: HardHat, description: "장비 조작과 안전 점검을 매뉴얼로 확인하세요.", mode: "rag" },
  maintenance: { icon: Wrench, description: "래더와 신호를 살펴 고장 원인을 찾아보세요.", mode: "ladder" },
  engineer: { icon: Cpu, description: "전기도면으로 고장 원인과 부품·배선을 확인하세요.", mode: "electrical" },
  manager: { icon: ChartNoAxesCombined, description: "가동 현황과 운영 지표를 한눈에 확인하세요.", mode: "cms" },
} satisfies Record<PersonaType, { icon: typeof HardHat; description: string; mode: LlmMode }>;

export default function Chat({ initialQuestioner }: { initialQuestioner: string }) {
  // 내부 state: 화면 접힘/선택 상태
  // 기능/목적: 좌/우 패널, 활성 답변과 선택 참조를 화면 전체에서 공유한다.
  const [isCitationCollapsed, setIsCitationCollapsed] = useState(true);
  const [activeAssistantMessageId, setActiveAssistantMessageId] = useState<string | null>(null);
  const [selectedCitation, setSelectedCitation] = useState<SelectedCitation>(null);
  const handleDocumentOpen = usePdfDocument();

  // 내부 state: 세션/설정 상태
  // 기능/목적: 질문자, 프롬프트, LLM 설정, 선택 세션을 질문 전송과 히스토리에 연결한다.
  const [questioner, setQuestioner] = useState(initialQuestioner);
  const [promptNo, setPromptNo] = useState<number | null>(null);
  const [selectedSessionId, setSelectedSessionId] = useState<number | null>(null);
  const { factoryId, setFactoryId, personaType, setPersonaType: setSelectedPersonaType, machineCode: selectedMachineCode, setMachineCode: setSelectedMachineCode, selectMachine, status: machineStatus, selectionStatus, selectionError, refreshMachines, machines, llmModel: selectedLlmModel, setLlmModel: setSelectedLlmModel } = useMachine();
  const [llmMode, setSelectedLlmMode] = useState<LlmMode>(PERSONA_CARDS[personaType].mode);
  const [messageJump, setMessageJump] = useState<{ messageId: number } | null>(null);
  const [historyRefreshKey, setHistoryRefreshKey] = useState(0);
  const [composerEpoch, setComposerEpoch] = useState(0);
  const [recommendationsEnabled, setRecommendationsEnabled] = useState(true);
  const [isSettingsOpen, setIsSettingsOpen] = useState(false);
  const settingsAtOpenRef = useRef<{ mode: LlmMode; persona: PersonaType } | null>(null);
  const isSessionResetPendingRef = useRef(false);
  const isHistorySessionSyncingRef = useRef(false);

  const { messages, sendQuestion, stopAnswer, retryLastAnswer, loadSessionMessages, resetChatState, pendingSessions, unreadAnswers, markAnswerRead, historyRevision, isLoading, isSessionLoading, error } = useChat({
    selectedSessionId,
    promptNo,
    selectedCitation: selectedCitation ? { message_id: Number(selectedCitation.messageId), chunk_index: selectedCitation.chunkIndex } : undefined,
    onDocument: document => {
      void handleDocumentOpen({
        documentKey: document.asset_url.split("#")[0], sourceDocName: document.document_name,
        pageRange: String(document.page), pageLabel: `p.${document.page}`, chunkText: "", referenceLabel: document.document_name,
      }, document);
    },
    onSessionId: (id) => {
      setSelectedSessionId(id);
      isSessionResetPendingRef.current = false;
    },
    factoryId,
  });

  const isWelcome = messages.length === 0 && selectedSessionId === null && !isSessionLoading && !isLoading;
  const selectedMachine = machines.find(machine => machine.machine_code === selectedMachineCode);
  const machineUnavailable = machineStatus !== "ready" || selectionStatus !== "ready" || !selectedMachine?.can_select;
  const factoryUnavailable = factoryId !== "yunam_origin" ? "신규 공장 연결 준비 중" : "";
  const personaUnavailable = {
    operator: "",
    maintenance: factoryUnavailable || (!selectedMachine?.has_ladder ? "래더 데이터 미준비" : ""),
    engineer: !selectedMachine?.has_electrical ? "전기도면 데이터 미준비" : "",
    manager: factoryUnavailable,
  };
  const selectedPersonaType = isWelcome && !PERSONA_VISIBILITY[personaType]
    ? VISIBLE_PERSONA_OPTIONS.find(option => !personaUnavailable[option.value])?.value
      ?? VISIBLE_PERSONA_OPTIONS[0]?.value ?? "operator"
    : personaType;
  const selectedLlmMode = selectedPersonaType === personaType ? llmMode : PERSONA_CARDS[selectedPersonaType].mode;

  const previousSettingsRef = useRef<{
    questioner: string;
    llmModel: LlmModel;
    llmMode: LlmMode;
    personaType: PersonaType;
  }>({
    questioner: questioner.trim(),
    llmModel: selectedLlmModel,
    llmMode: selectedLlmMode,
    personaType: selectedPersonaType,
  });

  const featureUnavailable = !machineUnavailable && (
    isWelcome && personaUnavailable[selectedPersonaType] ? personaUnavailable[selectedPersonaType]
    : selectedPersonaType === "engineer" && selectedLlmMode === "electrical"
      ? !selectedMachine?.has_electrical ? "선택한 설비의 전기도면 인덱스가 준비되지 않았습니다." : ""
      : !["ready", "partial"].includes(selectedMachine?.readiness ?? "")
        ? "선택한 장비의 매뉴얼 검색 데이터가 없습니다. 다른 장비 또는 사용 가능한 전기도면 모드를 선택해 주세요."
      : factoryId !== "yunam_origin" && (selectedPersonaType !== "operator" || !isOperatorRagMode(factoryId, selectedLlmMode))
        ? "정비·보전·관리자 기능은 신규 공장 연결 준비 중입니다." : "");
  const isPromptRequiredMissing =
    questioner.trim().length === 0 || machineUnavailable || Boolean(featureUnavailable);

  // 함수: 세션 초기화/전송
  // 기능/목적: 새 질문 시작과 질문 전송 시 세션 생성 정책을 한곳에서 처리한다.
  // In: QuestionPayload / Out: 메시지 전송, 세션 상태 초기화 또는 갱신
  const resetToNewSession = () => {
    setIsCitationCollapsed(true);
    setComposerEpoch(previous => previous + 1);
    setSelectedSessionId(null);
    setActiveAssistantMessageId(null);
    setSelectedCitation(null);
    isSessionResetPendingRef.current = false;
    resetChatState();
    setMessageJump(null);
  };

  const handleSettingsOpen = () => {
    settingsAtOpenRef.current = { mode: selectedLlmMode, persona: selectedPersonaType };
    setIsSettingsOpen(true);
    setRecommendationsEnabled(false);
  };

  const handleSettingsClose = (applied?: { mode: LlmMode; persona: PersonaType }) => {
    const previous = settingsAtOpenRef.current;
    settingsAtOpenRef.current = null;
    if (previous && applied && (previous.mode !== applied.mode || previous.persona !== applied.persona)
      && (selectedSessionId !== null || messages.length > 0)) {
      window.alert("모드 또는 페르소나가 변경되어 새 질문 화면으로 전환합니다. 기존 대화는 질문 이력에서 다시 확인할 수 있습니다.");
      resetToNewSession();
    }
    setIsSettingsOpen(false);
    setRecommendationsEnabled(true);
  };

  const handleDeleteSession = (sessionId: number) => {
    const unread = unreadAnswers.get(sessionId);
    if (unread !== undefined) markAnswerRead(sessionId, unread);
    if (selectedSessionId !== sessionId) return;
    resetToNewSession();
  };

  const handleSendQuestion = async (payload: QuestionPayload) => {
    if (isLoading || isSessionLoading || isPromptRequiredMissing) return false;
    if (selectedPersonaType !== personaType) {
      setSelectedPersonaType(selectedPersonaType);
      setSelectedLlmMode(selectedLlmMode);
    }
    setIsCitationCollapsed(false);
    return sendQuestion({
      ...payload,
      machineCode: selectedMachineCode,
      forceNewSession: isSessionResetPendingRef.current,
    });
  };

  const handleRetryAnswer = async () => {
    if (isLoading || isSessionLoading || isPromptRequiredMissing) return;
    await retryLastAnswer({
      llmModel: selectedLlmModel, llmMode: selectedLlmMode, personaType: selectedPersonaType,
    });
  };

  // 함수: 히스토리 세션 복원
  // 기능/목적: 선택한 히스토리의 메시지와 질문 설정을 현재 화면에 동기화한다.
  // In: sessionId, sessionMeta / Out: 세션 메시지 로드 및 설정 state 갱신
  const handleSelectSession = async (sessionId: number, sessionMeta?: HistorySessionMeta) => {
    setMessageJump(null);
    setIsCitationCollapsed(false);
    setRecommendationsEnabled(false);
    setComposerEpoch(previous => previous + 1);
    isHistorySessionSyncingRef.current = true;
    isSessionResetPendingRef.current = false;
    setActiveAssistantMessageId(null);
    setSelectedCitation(null);
    setSelectedSessionId(sessionId);

    setPromptNo(supportsRagPresets(factoryId) && sessionMeta?.promptName && sessionMeta.promptName !== "-" ? sessionMeta.promptNo ?? null : null);
    if (sessionMeta?.questioner && sessionMeta.questioner.trim().length > 0) {
      setQuestioner(sessionMeta.questioner);
    }

    if (sessionMeta?.llmModel) {
      const matchedModel = LLM_MODEL_OPTIONS.find((option) => option.value === sessionMeta.llmModel);
      if (matchedModel) setSelectedLlmModel(matchedModel.value);
    }

    if (sessionMeta?.llmMode) {
      // Restore sessions saved before the repair-history mode was renamed.
      const savedMode = sessionMeta.llmMode === "maintenance" ? "repairHistory" : sessionMeta.llmMode;
      const matchedMode = LLM_MODE_OPTIONS.find((option) => option.value === savedMode);
      if (matchedMode) setSelectedLlmMode(matchedMode.value);
    }

    const loaded = await loadSessionMessages(sessionId, sessionMeta?.promptName);
    if (loaded) {
      setSelectedMachineCode(loaded[0]?.machine_code ?? sessionMeta?.machineCode);
      if (sessionMeta?.targetMessageId) setMessageJump({ messageId: sessionMeta.targetMessageId });
      const lastAnswer = loaded.findLast(message => message.role === "assistant");
      const savedPersona = sessionMeta?.personaType ?? lastAnswer?.metadata?.persona_type;
      const mode = sessionMeta?.llmMode ?? lastAnswer?.llm_mode ?? selectedLlmMode;
      const intent = lastAnswer?.metadata?.intent as { type?: string } | undefined;
      const restoredPersona = PERSONA_OPTIONS.find(option => option.value === savedPersona)?.value
        ?? (mode === "rag" ? "operator" : mode === "ladder" ? "maintenance"
          : mode === "electrical" ? "engineer" : mode === "cms"
            ? (intent?.type === "root_cause_analysis" ? "engineer" : "manager") : selectedPersonaType);
      isHistorySessionSyncingRef.current = true;
      setSelectedPersonaType(restoredPersona);
      if (mode === "cms" && restoredPersona !== "manager") {
        setSelectedLlmMode(PERSONA_CARDS[restoredPersona].mode);
        isSessionResetPendingRef.current = true;
      }
      setRecommendationsEnabled(true);
    }
  };

  // 함수: 답변/참조 연동
  // 기능/목적: Answer와 Citation이 같은 assistant 메시지와 chunk를 보도록 맞춘다.
  // In: messageId, chunkIndex / Out: activeAssistantMessageId, selectedCitation 갱신
  const clearReferencePanels = useCallback(() => {
    setSelectedCitation(null);
  }, []);

  const handleAssistantSelect = useCallback(
    (messageId: string) => {
      setActiveAssistantMessageId(messageId);
      clearReferencePanels();
    },
    [clearReferencePanels]
  );

  const handleActiveAssistantChange = useCallback(
    (messageId: string | null) => {
      if (activeAssistantMessageId !== messageId) {
        clearReferencePanels();
      }
      setActiveAssistantMessageId(messageId);
    },
    [activeAssistantMessageId, clearReferencePanels]
  );

  const handleCitationSelect = useCallback((messageId: string, chunkIndex: number) => {
    setActiveAssistantMessageId(messageId);
    setSelectedCitation({ messageId, chunkIndex });
  }, []);

  const handleCitationToggle = useCallback(() => {
    setIsCitationCollapsed((prev) => !prev);
  }, []);

  // 함수: 설정 변경 감지
  // 기능/목적: 기존 세션에서 질문 설정이 바뀌면 다음 전송을 새 세션으로 분기한다.
  // In: 질문자/프롬프트/LLM 설정 / Out: isSessionResetPendingRef 갱신
  useEffect(() => {
    if (isSettingsOpen) return;
    const nextSettings = {
      questioner: questioner.trim(),
      llmModel: selectedLlmModel,
      llmMode: selectedLlmMode,
      personaType: selectedPersonaType,
    };

    const previousSettings = previousSettingsRef.current;
    if (isHistorySessionSyncingRef.current) {
      previousSettingsRef.current = nextSettings;
      isHistorySessionSyncingRef.current = false;
      return;
    }

    const isSettingsChanged =
      previousSettings.questioner !== nextSettings.questioner ||
      previousSettings.llmModel !== nextSettings.llmModel ||
      previousSettings.llmMode !== nextSettings.llmMode ||
      previousSettings.personaType !== nextSettings.personaType;

    if (isSettingsChanged && selectedSessionId !== null) {
      isSessionResetPendingRef.current = true;
    }

    previousSettingsRef.current = nextSettings;
  }, [questioner, selectedLlmModel, selectedLlmMode, selectedPersonaType, selectedSessionId, isSettingsOpen]);

  const lastAnswerIndex = messages.findLastIndex(({ role, metadata }) => role === "assistant" &&
    !metadata?.document_open_request && !metadata?.document_choices && !metadata?.opened_document);
  const lastAnswerMessage = messages[lastAnswerIndex];
  const precedingMessage = messages[lastAnswerIndex - 1];
  const lastUserMessage = precedingMessage?.role === "user" ? precedingMessage : undefined;
  const recommendationSource = isWelcome ? ({ operator: "manual", maintenance: "ladder", engineer: "electrical", manager: "cms_manager" } as const)[selectedPersonaType]
    : selectedLlmMode === "ladder" && selectedPersonaType === "maintenance"
    ? "ladder" : selectedLlmMode === "rag" && selectedPersonaType === "operator" ? "manual"
    : selectedLlmMode === "electrical" ? "electrical"
    : selectedLlmMode === "cms" && selectedPersonaType === "manager" ? "cms_manager" : null;
  const prepareRecommendations = isWelcome || (recommendationsEnabled || (isSettingsOpen && messages.length === 0 && selectedSessionId === null)) &&
    !isLoading && !isSessionLoading && !error && !lastAnswerMessage?.metadata?.request_failed &&
    (selectedLlmModel === "ollama_config" || selectedLlmModel === "vllm_config") && recommendationSource !== null;
  const recommendations = !machineUnavailable && !featureUnavailable && prepareRecommendations && recommendationSource ? (
    <RecommendedQuestions
      machineCode={selectedMachineCode}
      key={`${selectedLlmModel}:${recommendationSource}:${selectedSessionId}:${lastAnswerMessage?.message_id ?? "initial"}`}
      llmModel={selectedLlmModel}
      welcome={isWelcome}
      source={recommendationSource}
      visible={isWelcome || recommendationsEnabled}
      sessionId={selectedSessionId}
      question={lastUserMessage?.content ?? ""}
      answer={lastAnswerMessage?.content ?? ""}
      canSend={!isPromptRequiredMissing && !isLoading && !isSessionLoading}
      onSelect={async question => {
        if (isPromptRequiredMissing) return;
        await handleSendQuestion({
          question, questioner,
          llmModel: selectedLlmModel, llmMode: selectedLlmMode, personaType: selectedPersonaType,
        });
      }}
    />
  ) : null;

  // render
  return (
    <div className={`${styles.chatPage} tw-chat-page`}>
      <AppHeader onStartNewChat={resetToNewSession}>
        <div className={styles.headerSettings}>
          <p className={styles.releaseNotice}>
            <span>베타버전</span>
            <span>정식배포 12월31일</span>
          </p>
          <FactorySelect disabled={isSessionLoading || isSettingsOpen} onChange={factory => {
            resetToNewSession();
            setRecommendationsEnabled(true);
            setFactoryId(factory);
          }} />
          <PromptSetting
            promptNo={promptNo}
            onSelectPrompt={id => {
              if (id !== promptNo && selectedSessionId !== null) resetToNewSession();
              setPromptNo(id);
            }}
            selectedMachineCode={selectedMachineCode}
            machineSelectionDisabled={isSessionLoading}
            onSelectMachineCode={code => {
              if (isSessionLoading || !machines.some(machine => machine.machine_code === code && machine.can_select)) return;
              if (code !== selectedMachineCode) resetToNewSession();
              selectMachine(code);
            }}
            onOpen={handleSettingsOpen}
            onClose={handleSettingsClose}
            questioner={questioner}
            onQuestionerChange={setQuestioner}
            selectedLlmModel={selectedLlmModel}
            onSelectLlmModel={setSelectedLlmModel}
            selectedLlmMode={selectedLlmMode}
            onSelectLlmMode={setSelectedLlmMode}
            selectedPersonaType={selectedPersonaType}
            onSelectPersonaType={setSelectedPersonaType}
          />
        </div>
      </AppHeader>

      <ResizableChatLayout isCitationCollapsed={isCitationCollapsed} isWelcome={isWelcome}>
        <aside className="tw-chat-left" inert={machineStatus !== "ready"}>
          <section
            className={styles.chatHistoryPane}
          >
            <History
              key={JSON.stringify([factoryId, selectedMachine?.machine_code])}
              machineCode={selectedMachine?.machine_code}
              selectedSessionId={selectedSessionId}
              onSelectSession={handleSelectSession}
              onStartNewChat={resetToNewSession}
              onDeleteSession={handleDeleteSession}
              onHistoryRefresh={() => setHistoryRefreshKey((prev) => prev + 1)}
              refreshKey={historyRefreshKey + historyRevision}
              pendingSessions={pendingSessions}
              unreadAnswers={unreadAnswers}
            />
          </section>

        </aside>

        <main className={`tw-chat-center ${isWelcome ? styles.welcomeCenter : ""}`}>
          {isWelcome ? (
            <div className={styles.welcomeScroll}>
            <div className={styles.welcomeHero}>
              <Image src="/logo3.png" alt="" width={112} height={112} loading="eager" />
              <p className={styles.welcomeEyebrow}>YOUR KNOWLEDGE, CONNECTED</p>
              <h2>현장의 질문에,<br /> 근거 있는 답을.</h2>
              <p className={styles.welcomeDescription}>복잡한 매뉴얼부터 설비 문제까지.<br /> 질문하고, 답변의 근거까지 함께 확인하세요.</p>
            </div>
            {VISIBLE_PERSONA_OPTIONS.length > 0 && <section className={styles.personaPicker} aria-label="페르소나 선택">
              <p className={styles.personaGuide}>질문하기 전에 업무에 맞는 역할을 선택해 주세요. 선택한 역할에 맞춰 답변과 추천질문을 제공합니다.</p>
              <div className={styles.personaCards}>
                {VISIBLE_PERSONA_OPTIONS.map(persona => {
                  const card = PERSONA_CARDS[persona.value];
                  const Icon = card.icon;
                  const unavailable = personaUnavailable[persona.value];
                  return (
                    <button key={persona.value} type="button" className={`${styles.personaCard} ${personaStyles.theme}`} data-persona={persona.value}
                      aria-pressed={selectedPersonaType === persona.value}
                      disabled={machineUnavailable || Boolean(unavailable)}
                      title={unavailable || undefined}
                      onClick={() => {
                        setSelectedPersonaType(persona.value);
                        setSelectedLlmMode(card.mode);
                        setRecommendationsEnabled(true);
                      }}
                    >
                      <span className={styles.personaCardTop}><Icon size={23} aria-hidden="true" />
                        {selectedPersonaType === persona.value && <Check size={15} aria-hidden="true" />}
                      </span>
                      <strong>{persona.label}</strong>
                      <span className={styles.personaDescription}>{unavailable || card.description}</span>
                    </button>
                  );
                })}
              </div>
            </section>}
            {recommendations}
            </div>
          ) : <section className={styles.chatAnswerPane}>
            <div className={styles.chatAnswerSplit}>
              <div className={styles.chatAnswerMain}>
                <Answer
                  ladderMode={selectedPersonaType === "maintenance" && selectedLlmMode === "ladder"}
                  unreadMessageId={selectedSessionId === null ? undefined : unreadAnswers.get(selectedSessionId)}
                  onAnswerRead={markAnswerRead}
                  messageJump={messageJump}
                  canExplainFigure={selectedLlmModel === "vllm_config"}
                  recommendations={messages.length === 0 ? recommendations : null}
                  messages={messages}
                  selectedCitation={selectedCitation}
                  onAssistantSelect={handleAssistantSelect}
                  onActiveAssistantChange={handleActiveAssistantChange}
                  onCitationSelect={handleCitationSelect}
                  isGenerating={isLoading}
                  onStop={stopAnswer}
                  onRetry={handleRetryAnswer}
                  showHeader={false}
                />
              </div>
            </div>
          </section>}

          <section className={styles.chatQuestionPane}>
            {selectionStatus === "loading" && <p role="status">선택한 장비의 매뉴얼을 확인하고 있습니다.</p>}
            {selectionError && <p role="alert">{selectionError} <button type="button" onClick={refreshMachines}>다시 확인</button></p>}
            {machineStatus === "ready" && machineUnavailable && selectionStatus !== "loading" && !selectionError && <p role="status">{selectedMachine?.has_documents === false
              ? "매뉴얼이 등록되지 않아 준비 중인 장비입니다. 채팅을 사용할 수 없습니다."
              : "검색 데이터가 준비된 사용 가능한 장비를 선택해 주세요."}</p>}
            {featureUnavailable && <p role="status">{featureUnavailable}</p>}
            {selectedMachine?.readiness === "partial" && <p role="status">일부 미구축 · 등록 문서 {selectedMachine.document_count}개 중 {selectedMachine.searchable_document_count}개 검색 가능</p>}
            {error && <p role="alert">{error}</p>}
            <Question
              key={composerEpoch}
              welcome={isWelcome}
              isBusy={isLoading || isSessionLoading || machineUnavailable || Boolean(featureUnavailable)}
              questioner={questioner}
              selectedLlmModel={selectedLlmModel}
              selectedLlmMode={selectedLlmMode}
              selectedPersonaType={selectedPersonaType}
              onSend={handleSendQuestion}
              recommendations={lastAnswerMessage && recommendations ? (
                <RecommendationPopover key={`${recommendationSource}:${selectedSessionId}:${lastAnswerMessage.message_id}`}>
                  {recommendations}
                </RecommendationPopover>
              ) : null}
            />
          </section>
          {isWelcome && <>
            <p className={styles.welcomeNotice}><Info size={17} aria-hidden="true" />AI 답변은 참고 자료와 함께 확인해 주세요.</p>
          </>}
        </main>

        {!isWelcome && <aside className="tw-chat-right">
          <section
            className={`${styles.chatCitationPane} ${
              isCitationCollapsed ? styles.chatCitationPaneCollapsed : ""
            }`}
          >
            <Citation
              canExplainFigure={selectedLlmModel === "vllm_config"}
              isNewQuestion={isWelcome}
              isCollapsed={isCitationCollapsed}
              onToggle={handleCitationToggle}
              messages={messages}
              isLoading={isLoading}
              activeAssistantMessageId={activeAssistantMessageId}
              selectedCitation={selectedCitation}
              onCitationSelect={handleCitationSelect}
              onDocumentOpen={handleDocumentOpen}
            />
          </section>
        </aside>}


      </ResizableChatLayout>
    </div>
  );
}
