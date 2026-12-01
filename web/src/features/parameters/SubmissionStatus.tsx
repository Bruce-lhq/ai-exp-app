import { useEffect, useSyncExternalStore } from "react";
import { RotateCcw, X } from "lucide-react";
import {
  submissionSnapshot,
  subscribeSubmissions,
  processSubmissions,
  retrySubmission,
  dismissSubmission,
} from "./submissions";
import {
  dismissTicket,
  refreshTickets,
  retryTicket,
  subscribeTickets,
  ticketSnapshot,
} from "../matrix/trialRequests";

const taskLabels = {
  pending: "等待提交",
  submitting: "正在提交",
  done: "已提交",
  failed: "提交未确认",
};

const ticketLabels = {
  pending: "等待登记",
  queued: "后台排队",
  submitting: "正在提交",
  submitted: "已加入实验队列",
  failed: "提交失败",
  unknown: "回执未确认",
};

export function SubmissionStatus() {
  const tasks = useSyncExternalStore(subscribeSubmissions, submissionSnapshot).filter(
    (t) => t.state !== "done",
  );
  const tickets = useSyncExternalStore(subscribeTickets, ticketSnapshot).filter(
    (t) => t.status !== "submitted",
  );

  useEffect(() => {
    void processSubmissions();
    refreshTickets();
    const timer = window.setInterval(refreshTickets, 3000);
    document.addEventListener("visibilitychange", refreshTickets);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", refreshTickets);
    };
  }, []);

  if (!tasks.length && !tickets.length) return null;

  const active =
    tasks.filter((t) => ["pending", "submitting"].includes(t.state)).length +
    tickets.filter((t) => ["pending", "queued", "submitting"].includes(t.status)).length;
  const attention =
    tasks.filter((t) => t.state === "failed").length +
    tickets.filter((t) => ["failed", "unknown"].includes(t.status)).length;

  const summaryParts: string[] = [];
  if (active > 0) summaryParts.push(`${active} 个处理中`);
  if (attention > 0) summaryParts.push(`${attention} 个需检查`);

  return (
    <details className="submission-status" aria-label="实验提交状态">
      <summary>
        {active > 0 && <span className="spinner" />}
        <span aria-live="polite">实验提交 · {summaryParts.join(" · ")}</span>
      </summary>
      {tasks.map((task) => (
        <div className="submission-status-row" key={`task:${task.id}`}>
          <span>
            <strong>{task.draft.display_name}</strong>
            <small>
              {taskLabels[task.state]}
              {task.error && `：${task.error}。重试会复用原请求，避免重复创建。`}
              {!!task.warnings?.length && `；参数提示：${task.warnings.join("；")}`}
            </small>
          </span>
          {task.state === "failed" && (
            <button onClick={() => retrySubmission(task.id)} aria-label={`重试提交 ${task.draft.display_name}`}>
              <RotateCcw size={14} />
              重试
            </button>
          )}
          {task.state === "failed" && (
            <button
              className="icon"
              aria-label={`关闭提交提示 ${task.draft.display_name}`}
              title="只关闭提示，不停止云端实验"
              onClick={() => dismissSubmission(task.id)}
            >
              <X size={14} />
            </button>
          )}
        </div>
      ))}
      {tickets.map((ticket) => (
        <div className="submission-status-row" key={`ticket:${ticket.id}`}>
          <span>
            <strong>
              {ticket.title} · {ticket.draft.machine}
            </strong>
            <small>
              {ticketLabels[ticket.status]}
              {ticket.error && ` · ${ticket.error}`}
            </small>
          </span>
          {ticket.status === "unknown" && (
            <button onClick={() => retryTicket(ticket)} title="使用原请求重新确认">
              <RotateCcw size={14} />
              重试原请求
            </button>
          )}
          {["failed", "unknown"].includes(ticket.status) && (
            <button
              className="icon"
              onClick={() => dismissTicket(ticket.id)}
              aria-label={`关闭提交提示 ${ticket.title}`}
              title="关闭此条提示"
            >
              <X size={15} />
            </button>
          )}
        </div>
      ))}
    </details>
  );
}
