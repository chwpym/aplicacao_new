import React, { useState } from "react";
import { AlertTriangle, ShieldAlert, WifiOff, Clock, KeyRound, ChevronDown, ChevronUp, X } from "lucide-react";

export interface ProviderWarning {
  provedor_id?: number;
  provedor: string;
  code: string;
  message: string;
}

interface ProviderAlertsBannerProps {
  warnings: ProviderWarning[];
  onDismiss: () => void;
}

const getCategoryMeta = (code: string) => {
  switch (code) {
    case "auth_failed":
    case "unauthorized":
    case "missing_credentials":
      return {
        label: "Falha de Login",
        severity: "danger" as const,
        Icon: ShieldAlert,
      };
    case "missing_env":
      return {
        label: "Variável Ausente",
        severity: "danger" as const,
        Icon: KeyRound,
      };
    case "timeout":
      return {
        label: "Tempo Esgotado",
        severity: "warning" as const,
        Icon: Clock,
      };
    case "network_error":
    case "auth_unavailable":
    case "server_error":
      return {
        label: "Catálogo Indisponível",
        severity: "warning" as const,
        Icon: WifiOff,
      };
    default:
      return {
        label: "Erro no Provedor",
        severity: "warning" as const,
        Icon: AlertTriangle,
      };
  }
};

export const ProviderAlertsBanner: React.FC<ProviderAlertsBannerProps> = ({
  warnings,
  onDismiss,
}) => {
  const [expanded, setExpanded] = useState(false);

  if (!warnings || warnings.length === 0) return null;

  const isSingle = warnings.length === 1;
  const hasDanger = warnings.some(
    (w) => getCategoryMeta(w.code).severity === "danger"
  );

  const containerStyle = hasDanger
    ? "bg-rose-50/90 dark:bg-rose-950/35 border-rose-200 dark:border-rose-500/30 text-rose-900 dark:text-rose-100"
    : "bg-amber-50/90 dark:bg-amber-950/35 border-amber-200 dark:border-amber-500/30 text-amber-900 dark:text-amber-100";

  const badgeStyle = (severity: "danger" | "warning") =>
    severity === "danger"
      ? "bg-rose-500/15 text-rose-700 dark:text-rose-300 border-rose-500/30"
      : "bg-amber-500/15 text-amber-700 dark:text-amber-300 border-amber-500/30";

  if (isSingle) {
    const w = warnings[0];
    const { label, severity, Icon } = getCategoryMeta(w.code);
    return (
      <div
        role="alert"
        className={`rounded-2xl border p-4 shadow-sm backdrop-blur-sm transition-all ${containerStyle}`}
      >
        <div className="flex items-start justify-between gap-3">
          <div className="flex items-start gap-3 min-w-0">
            <div
              className={`mt-0.5 p-2 rounded-xl border shrink-0 ${badgeStyle(severity)}`}
            >
              <Icon className="w-5 h-5" />
            </div>
            <div className="min-w-0 space-y-1">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-bold text-sm tracking-wide">
                  {w.provedor}
                </span>
                <span
                  className={`text-[11px] font-semibold px-2 py-0.5 rounded-full border ${badgeStyle(severity)}`}
                >
                  {label}
                </span>
              </div>
              <p className="text-sm leading-relaxed opacity-90 break-words">
                {w.message}
              </p>
            </div>
          </div>

          <button
            type="button"
            onClick={onDismiss}
            aria-label="Fechar aviso"
            className="p-1.5 rounded-lg hover:bg-black/5 dark:hover:bg-white/10 transition-colors shrink-0"
          >
            <X className="w-4 h-4 opacity-70" />
          </button>
        </div>
      </div>
    );
  }

  return (
    <div
      role="alert"
      className={`rounded-2xl border p-4 shadow-sm backdrop-blur-sm transition-all ${containerStyle}`}
    >
      <div className="flex items-center justify-between gap-3">
        <div className="flex items-center gap-3 min-w-0">
          <div
            className={`p-2 rounded-xl border shrink-0 ${badgeStyle(hasDanger ? "danger" : "warning")}`}
          >
            <AlertTriangle className="w-5 h-5" />
          </div>
          <div className="min-w-0">
            <p className="font-bold text-sm">
              {warnings.length} provedores apresentaram problemas nesta busca
            </p>
            <p className="text-xs opacity-80 truncate">
              {warnings.map((w) => w.provedor).join(", ")}
            </p>
          </div>
        </div>

        <div className="flex items-center gap-2 shrink-0">
          <button
            type="button"
            onClick={() => setExpanded((prev) => !prev)}
            aria-expanded={expanded}
            className="inline-flex items-center gap-1.5 text-xs font-semibold px-3 py-1.5 rounded-xl bg-black/5 dark:bg-white/10 hover:bg-black/10 dark:hover:bg-white/15 transition-colors"
          >
            {expanded ? (
              <>
                Ocultar <ChevronUp className="w-3.5 h-3.5" />
              </>
            ) : (
              <>
                Ver detalhes <ChevronDown className="w-3.5 h-3.5" />
              </>
            )}
          </button>

          <button
            type="button"
            onClick={onDismiss}
            aria-label="Fechar avisos"
            className="p-1.5 rounded-lg hover:bg-black/5 dark:hover:bg-white/10 transition-colors"
          >
            <X className="w-4 h-4 opacity-70" />
          </button>
        </div>
      </div>

      {expanded && (
        <ul className="mt-3 pt-3 border-t border-current/10 space-y-2">
          {warnings.map((w, idx) => {
            const { label, severity, Icon } = getCategoryMeta(w.code);
            return (
              <li
                key={`${w.provedor}-${idx}`}
                className="flex items-start gap-2.5 text-xs bg-white/50 dark:bg-black/20 rounded-xl p-2.5 border border-current/10"
              >
                <Icon className="w-4 h-4 mt-0.5 shrink-0 opacity-80" />
                <div className="min-w-0 space-y-0.5">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="font-bold">{w.provedor}</span>
                    <span
                      className={`text-[10px] font-semibold px-1.5 py-0.5 rounded-full border ${badgeStyle(severity)}`}
                    >
                      {label}
                    </span>
                  </div>
                  <p className="opacity-90 break-words leading-relaxed">
                    {w.message}
                  </p>
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
};
