import type { CSSProperties } from "react";
import type { PrivateSendRequest } from "../../types/agents";

export type PrivateSendChoice = "send" | "decline";

const btn: CSSProperties = {
  padding: "6px 14px", borderRadius: 7, fontSize: "0.8125rem", fontWeight: 600, fontFamily: "inherit",
};

/**
 * Asked each time a task needs Claude to read records that are otherwise kept out of it.
 * Nothing is sent unless the person chooses "Send to Claude".
 */
export default function PrivateSendPrompt({
  request, decision, disabled, onDecide,
}: {
  request: PrivateSendRequest;
  decision?: PrivateSendChoice | undefined;
  disabled?: boolean | undefined;
  onDecide: (choice: PrivateSendChoice) => void;
}) {
  const n = request.row_count;
  const what = `${n.toLocaleString("en-US")} ${request.title}`;
  return (
    <div
      role="group"
      aria-label="Send records to Claude?"
      data-testid="private-send-prompt"
      style={{
        border: "1px solid var(--border-subtle-2, #d1d5db)", borderRadius: 10, padding: "12px 14px",
        background: "var(--surface-subtle, #f9fafb)", color: "var(--text-primary, #111)", fontSize: "0.8125rem",
        display: "flex", flexDirection: "column", gap: 8, maxWidth: "100%",
      }}
    >
      <strong style={{ fontSize: "0.875rem" }}>Send {what} to Claude?</strong>
      {request.columns.length > 0 && (
        <span style={{ color: "var(--text-secondary, #666)", fontSize: "0.75rem" }}>Columns: {request.columns.join(", ")}</span>
      )}
      <span>Claude will read these records. They won't be sent otherwise.</span>
      {decision ? (
        <span role="status" style={{ color: "var(--text-secondary, #666)" }}>
          {decision === "send" ? "You chose to send them to Claude." : "You chose not to send them. Claude has not seen them."}
        </span>
      ) : (
        <div style={{ display: "flex", gap: 8 }}>
          <button type="button" disabled={disabled} onClick={() => onDecide("send")}
            style={{ ...btn, border: "none", background: "var(--twilio-red, #e22)", color: "#fff", cursor: disabled ? "not-allowed" : "pointer", opacity: disabled ? 0.5 : 1 }}>
            Send to Claude
          </button>
          <button type="button" disabled={disabled} onClick={() => onDecide("decline")}
            style={{ ...btn, border: "1px solid var(--border-subtle-2, #d1d5db)", background: "transparent", color: "var(--text-primary, #111)", cursor: disabled ? "not-allowed" : "pointer", opacity: disabled ? 0.5 : 1 }}>
            Don't send
          </button>
        </div>
      )}
    </div>
  );
}
