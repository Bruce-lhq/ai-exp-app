import { useEffect, useSyncExternalStore } from "react";
import { RotateCcw, X } from "lucide-react";
import { dismissTicket, refreshTickets, retryTicket, subscribeTickets, ticketSnapshot } from "./trialRequests";

const labels = { pending: "等待登记", queued: "后台排队", submitting: "正在提交", submitted: "已加入实验队列", failed: "提交失败", unknown: "回执未确认" };
export function MatrixTrialStatus() {
  const tickets = useSyncExternalStore(subscribeTickets, ticketSnapshot);
  useEffect(() => {
    refreshTickets();
    const timer = window.setInterval(refreshTickets, 3000);
    document.addEventListener("visibilitychange", refreshTickets);
    return () => { clearInterval(timer); document.removeEventListener("visibilitychange", refreshTickets); };
  }, []);
  if (!tickets.length) return null;
  const active = tickets.filter(t => ["pending", "queued", "submitting"].includes(t.status)).length;
  const attention = tickets.filter(t => ["failed", "unknown"].includes(t.status)).length;
  return <details className="submission-status" aria-label="学习率实验提交">
    <summary><span aria-live="polite">学习率实验 · {active} 个处理中 · {tickets.length - active - attention} 个已入队{attention > 0 && " · " + attention + " 个需检查"}</span></summary>
    {tickets.map(ticket => <div className="submission-status-row" key={ticket.id}>
      <span><strong>{ticket.title} · {ticket.draft.machine}</strong>
        <small>{labels[ticket.status]}{ticket.error && " · " + ticket.error}</small>
        <small>请求 {ticket.id}{ticket.runId && " · 运行 " + ticket.runId}</small>
      </span>
      {ticket.status === "unknown" && <button onClick={() => retryTicket(ticket)} title="使用原请求编号重新确认"><RotateCcw size={14}/>重试原请求</button>}
      {["failed", "submitted"].includes(ticket.status) && <button className="icon" onClick={() => dismissTicket(ticket.id)} aria-label="关闭学习率提交提示"><X size={15}/></button>}
    </div>)}
  </details>;
}
