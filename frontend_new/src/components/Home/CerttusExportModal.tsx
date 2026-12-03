import React, { useState, useEffect, useMemo } from "react";
import { createPortal } from "react-dom";
import { X, FileSpreadsheet, Car, PackageCheck, Download } from "lucide-react";
import {
  buildCerttusRows,
  exportCerttusRows,
  type CerttusExportMode,
  type CerttusRowData,
} from "../../utils/certtusExport";

interface CerttusExportModalProps {
  isOpen: boolean;
  onClose: () => void;
  displayResults: any[];
  partId: string;
}

const COMMON_MOP_POTENCIAS = [
  "TODOS",
  "1.0",
  "1.0 8V",
  "1.0 12V",
  "1.0 16V",
  "1.3",
  "1.4",
  "1.4 8V",
  "1.4 16V",
  "1.5",
  "1.6",
  "1.6 8V",
  "1.6 16V",
  "1.8",
  "1.8 8V",
  "1.8 16V",
  "2.0",
  "2.0 8V",
  "2.0 16V",
  "2.2",
  "2.4",
  "2.5",
  "2.5 20V",
  "2.8",
  "3.0",
];

export const CerttusExportModal: React.FC<CerttusExportModalProps> = ({
  isOpen,
  onClose,
  displayResults,
  partId,
}) => {
  const [mode, setMode] = useState<CerttusExportMode>("somente_veiculos");
  const [rows, setRows] = useState<CerttusRowData[]>([]);
  const [globalCodigo, setGlobalCodigo] = useState(partId || "");

  useEffect(() => {
    if (isOpen) {
      setRows(buildCerttusRows(displayResults, partId));
      setGlobalCodigo(partId || "");
    }
  }, [isOpen, displayResults, partId]);

  useEffect(() => {
    if (!isOpen) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    document.addEventListener("keydown", handleKeyDown);
    return () => document.removeEventListener("keydown", handleKeyDown);
  }, [isOpen, onClose]);

  const selectedCount = useMemo(
    () => rows.filter((r) => r.selected).length,
    [rows]
  );

  const allSelected = rows.length > 0 && selectedCount === rows.length;

  if (!isOpen) return null;

  const handleToggleAll = () => {
    const next = !allSelected;
    setRows((prev) => prev.map((r) => ({ ...r, selected: next })));
  };

  const handleRowChange = (
    index: number,
    field: keyof CerttusRowData,
    value: string | boolean
  ) => {
    setRows((prev) =>
      prev.map((r, i) => (i === index ? { ...r, [field]: value } : r))
    );
  };

  const handleGlobalCodigoChange = (val: string) => {
    setGlobalCodigo(val);
    setRows((prev) => prev.map((r) => ({ ...r, codigoFabricante: val })));
  };

  const handleDownload = () => {
    if (selectedCount === 0) return;
    exportCerttusRows(rows, mode, globalCodigo || partId);
    onClose();
  };

  const isVehiclesOnly = mode === "somente_veiculos";

  return createPortal(
    <div
      className="fixed inset-0 z-[9999] flex items-center justify-center bg-slate-900/60 backdrop-blur-sm p-3 sm:p-6"
      onClick={onClose}
    >
      <div
        className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl shadow-2xl w-full max-w-6xl max-h-[90vh] flex flex-col overflow-hidden"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div className="flex items-center justify-between px-5 py-4 border-b border-slate-200 dark:border-slate-800">
          <div className="flex items-center gap-2.5">
            <div className="p-2 rounded-xl bg-cyan-500/10 text-cyan-600 dark:text-cyan-400">
              <FileSpreadsheet size={18} />
            </div>
            <div>
              <h3 className="font-bold text-sm sm:text-base text-slate-900 dark:text-slate-100">
                Exportar Layout Certtus (Manual)
              </h3>
              <p className="text-xs text-slate-500 dark:text-slate-400">
                Escolha o modo de importação e ajuste os campos antes de baixar o Excel.
              </p>
            </div>
          </div>
          <button
            onClick={onClose}
            className="p-1.5 rounded-lg text-slate-400 hover:text-slate-600 dark:hover:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors"
            aria-label="Fechar"
          >
            <X size={18} />
          </button>
        </div>

        {/* Mode selector + Global Código Fabricante */}
        <div className="px-5 py-3.5 bg-slate-50/70 dark:bg-slate-950/40 border-b border-slate-200 dark:border-slate-800 flex flex-col gap-3">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
            <button
              type="button"
              onClick={() => setMode("somente_veiculos")}
              className={`flex items-start gap-3 p-3 rounded-xl border text-left transition-all ${
                isVehiclesOnly
                  ? "border-cyan-500 bg-cyan-50/70 dark:bg-cyan-950/30 ring-1 ring-cyan-500/30"
                  : "border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 hover:border-slate-300 dark:hover:border-slate-700"
              }`}
            >
              <Car
                size={18}
                className={
                  isVehiclesOnly
                    ? "text-cyan-600 dark:text-cyan-400 mt-0.5 shrink-0"
                    : "text-slate-400 mt-0.5 shrink-0"
                }
              />
              <div>
                <div className="text-xs font-bold text-slate-900 dark:text-slate-100">
                  1. Somente Modelos de Veículos
                </div>
                <div className="text-[11px] text-slate-500 dark:text-slate-400 mt-0.5">
                  Deixa a Coluna A (Código Fabricante) e Especificações vazias. Cadastra os carros no Certtus sem erro de produto ou e-commerce.
                </div>
              </div>
            </button>

            <button
              type="button"
              onClick={() => setMode("completo")}
              className={`flex items-start gap-3 p-3 rounded-xl border text-left transition-all ${
                !isVehiclesOnly
                  ? "border-cyan-500 bg-cyan-50/70 dark:bg-cyan-950/30 ring-1 ring-cyan-500/30"
                  : "border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 hover:border-slate-300 dark:hover:border-slate-700"
              }`}
            >
              <PackageCheck
                size={18}
                className={
                  !isVehiclesOnly
                    ? "text-cyan-600 dark:text-cyan-400 mt-0.5 shrink-0"
                    : "text-slate-400 mt-0.5 shrink-0"
                }
              />
              <div>
                <div className="text-xs font-bold text-slate-900 dark:text-slate-100">
                  2. Completo (Produto + Veículos + Especificações)
                </div>
                <div className="text-[11px] text-slate-500 dark:text-slate-400 mt-0.5">
                  Inclui Código Fabricante, Localização, Lado e Aplicação. O produto precisa já estar salvo no Certtus.
                </div>
              </div>
            </button>
          </div>

          {!isVehiclesOnly && (
            <div className="flex flex-wrap items-center gap-2 pt-1">
              <label className="text-xs font-semibold text-slate-700 dark:text-slate-300">
                Código Fabricante (Coluna A):
              </label>
              <input
                type="text"
                value={globalCodigo}
                onChange={(e) => handleGlobalCodigoChange(e.target.value)}
                placeholder="Ex: 5C6945105A"
                className="px-2.5 py-1 text-xs rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-900 text-slate-900 dark:text-slate-100 focus:ring-1 focus:ring-cyan-500 outline-none w-52"
              />
              <span className="text-[11px] text-slate-500 dark:text-slate-400">
                Aplicado a todas as linhas abaixo.
              </span>
            </div>
          )}
        </div>

        {/* Editable Table */}
        <div className="flex-1 overflow-auto p-4">
          <datalist id="certtus-mop-potencias">
            {COMMON_MOP_POTENCIAS.map((p) => (
              <option key={p} value={p} />
            ))}
          </datalist>

          <table className="w-full text-xs border-collapse">
            <thead>
              <tr className="bg-slate-100 dark:bg-slate-800/80 text-slate-600 dark:text-slate-300 text-left">
                <th className="p-2 border border-slate-200 dark:border-slate-700 w-8 text-center">
                  <input
                    type="checkbox"
                    checked={allSelected}
                    onChange={handleToggleAll}
                    aria-label="Selecionar todas as linhas"
                  />
                </th>
                <th className="p-2 border border-slate-200 dark:border-slate-700">Marca</th>
                <th className="p-2 border border-slate-200 dark:border-slate-700">Modelo</th>
                <th className="p-2 border border-slate-200 dark:border-slate-700">Versão</th>
                <th className="p-2 border border-slate-200 dark:border-slate-700">
                  Potência/Motor (MOP)
                </th>
                <th className="p-2 border border-slate-200 dark:border-slate-700 w-20">Ano Ini</th>
                <th className="p-2 border border-slate-200 dark:border-slate-700 w-20">Ano Fim</th>
                <th className="p-2 border border-slate-200 dark:border-slate-700 w-20">Comb.</th>
                <th className="p-2 border border-slate-200 dark:border-slate-700">Cód. Motor</th>
                {!isVehiclesOnly && (
                  <>
                    <th className="p-2 border border-slate-200 dark:border-slate-700 w-20">Loc.</th>
                    <th className="p-2 border border-slate-200 dark:border-slate-700 w-16">Lado</th>
                  </>
                )}
              </tr>
            </thead>
            <tbody>
              {rows.map((row, idx) => (
                <tr
                  key={idx}
                  className={`border-b border-slate-200 dark:border-slate-800 ${
                    row.selected
                      ? "bg-white dark:bg-slate-900"
                      : "bg-slate-50 dark:bg-slate-950/60 opacity-50"
                  }`}
                >
                  <td className="p-1.5 border border-slate-200 dark:border-slate-800 text-center">
                    <input
                      type="checkbox"
                      checked={row.selected}
                      onChange={(e) =>
                        handleRowChange(idx, "selected", e.target.checked)
                      }
                    />
                  </td>
                  <td className="p-1 border border-slate-200 dark:border-slate-800">
                    <input
                      type="text"
                      value={row.marca}
                      onChange={(e) => handleRowChange(idx, "marca", e.target.value)}
                      className="w-full px-1.5 py-1 bg-transparent rounded focus:bg-slate-50 dark:focus:bg-slate-800 outline-none"
                    />
                  </td>
                  <td className="p-1 border border-slate-200 dark:border-slate-800">
                    <input
                      type="text"
                      value={row.modelo}
                      onChange={(e) => handleRowChange(idx, "modelo", e.target.value)}
                      className="w-full px-1.5 py-1 bg-transparent rounded focus:bg-slate-50 dark:focus:bg-slate-800 outline-none"
                    />
                  </td>
                  <td className="p-1 border border-slate-200 dark:border-slate-800">
                    <input
                      type="text"
                      value={row.versao}
                      onChange={(e) => handleRowChange(idx, "versao", e.target.value)}
                      className="w-full px-1.5 py-1 bg-transparent rounded focus:bg-slate-50 dark:focus:bg-slate-800 outline-none"
                    />
                  </td>
                  <td className="p-1 border border-slate-200 dark:border-slate-800">
                    <input
                      type="text"
                      list="certtus-mop-potencias"
                      value={row.potenciaMotor}
                      onChange={(e) =>
                        handleRowChange(idx, "potenciaMotor", e.target.value)
                      }
                      className="w-full px-1.5 py-1 bg-cyan-50/40 dark:bg-cyan-950/20 border border-cyan-200/60 dark:border-cyan-900/60 rounded focus:border-cyan-500 outline-none font-medium"
                    />
                  </td>
                  <td className="p-1 border border-slate-200 dark:border-slate-800">
                    <input
                      type="text"
                      value={row.anoInicio}
                      onChange={(e) =>
                        handleRowChange(idx, "anoInicio", e.target.value)
                      }
                      className="w-full px-1.5 py-1 bg-transparent rounded focus:bg-slate-50 dark:focus:bg-slate-800 outline-none"
                    />
                  </td>
                  <td className="p-1 border border-slate-200 dark:border-slate-800">
                    <input
                      type="text"
                      value={row.anoFim}
                      onChange={(e) => handleRowChange(idx, "anoFim", e.target.value)}
                      className="w-full px-1.5 py-1 bg-transparent rounded focus:bg-slate-50 dark:focus:bg-slate-800 outline-none"
                    />
                  </td>
                  <td className="p-1 border border-slate-200 dark:border-slate-800">
                    <input
                      type="text"
                      value={row.combustivel}
                      onChange={(e) =>
                        handleRowChange(idx, "combustivel", e.target.value)
                      }
                      className="w-full px-1.5 py-1 bg-transparent rounded focus:bg-slate-50 dark:focus:bg-slate-800 outline-none"
                    />
                  </td>
                  <td className="p-1 border border-slate-200 dark:border-slate-800">
                    <input
                      type="text"
                      value={row.codigoNomeMotor}
                      onChange={(e) =>
                        handleRowChange(idx, "codigoNomeMotor", e.target.value)
                      }
                      className="w-full px-1.5 py-1 bg-transparent rounded focus:bg-slate-50 dark:focus:bg-slate-800 outline-none"
                    />
                  </td>
                  {!isVehiclesOnly && (
                    <>
                      <td className="p-1 border border-slate-200 dark:border-slate-800">
                        <input
                          type="text"
                          value={row.localizacao}
                          onChange={(e) =>
                            handleRowChange(idx, "localizacao", e.target.value)
                          }
                          placeholder="DIAN/TRAS"
                          className="w-full px-1.5 py-1 bg-transparent rounded focus:bg-slate-50 dark:focus:bg-slate-800 outline-none"
                        />
                      </td>
                      <td className="p-1 border border-slate-200 dark:border-slate-800">
                        <input
                          type="text"
                          value={row.lado}
                          onChange={(e) => handleRowChange(idx, "lado", e.target.value)}
                          placeholder="LD/LE"
                          className="w-full px-1.5 py-1 bg-transparent rounded focus:bg-slate-50 dark:focus:bg-slate-800 outline-none"
                        />
                      </td>
                    </>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        {/* Footer */}
        <div className="flex flex-col sm:flex-row items-center justify-between gap-3 px-5 py-3.5 border-t border-slate-200 dark:border-slate-800 bg-slate-50/70 dark:bg-slate-950/40">
          <div className="text-xs text-slate-600 dark:text-slate-400">
            <span className="font-bold text-slate-900 dark:text-slate-100">
              {selectedCount}
            </span>{" "}
            de {rows.length} linha(s) selecionada(s) • Modo:{" "}
            <span className="font-semibold text-cyan-600 dark:text-cyan-400">
              {isVehiclesOnly ? "Somente Veículos" : "Completo"}
            </span>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={onClose}
              className="px-4 py-2 text-xs font-semibold rounded-xl border border-slate-300 dark:border-slate-700 text-slate-700 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors"
            >
              Cancelar
            </button>
            <button
              type="button"
              onClick={handleDownload}
              disabled={selectedCount === 0}
              className="flex items-center gap-2 px-4 py-2 text-xs font-semibold rounded-xl bg-cyan-600 hover:bg-cyan-700 disabled:opacity-50 text-white transition-colors shadow-sm"
            >
              <Download size={14} /> Baixar Planilha Certtus (.xlsx)
            </button>
          </div>
        </div>
      </div>
    </div>,
    document.body,
  );
};
