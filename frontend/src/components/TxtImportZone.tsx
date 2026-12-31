import { useCallback, useEffect, useRef, useState } from "react";

import { createNote, errorMessage, importTxt } from "../api";

interface TxtImportZoneProps {
  onImported: () => void | Promise<void>;
  onFeedback: (message: string) => void;
}

export default function TxtImportZone({ onImported, onFeedback }: TxtImportZoneProps) {
  const [dragOver, setDragOver] = useState(false);
  const [busy, setBusy] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);

  const importPaths = useCallback(
    async (paths: string[]) => {
      const txtPaths = paths.filter((path) => path.toLowerCase().endsWith(".txt"));
      if (txtPaths.length === 0) {
        onFeedback("仅支持导入 .txt 文件");
        return;
      }
      setBusy(true);
      try {
        const result = await importTxt(txtPaths);
        onFeedback(`已导入 ${result.imported} 个 .txt 草稿`);
        await onImported();
      } catch (error) {
        onFeedback(errorMessage(error));
      } finally {
        setBusy(false);
      }
    },
    [onFeedback, onImported],
  );

  const importFilesFallback = useCallback(
    async (files: File[]) => {
      const txtFiles = files.filter((file) => file.name.toLowerCase().endsWith(".txt"));
      if (txtFiles.length === 0) {
        onFeedback("仅支持导入 .txt 文件");
        return;
      }
      const paths = txtFiles
        .map((file) => (file as File & { path?: string }).path)
        .filter((path): path is string => Boolean(path));
      if (paths.length === txtFiles.length) {
        await importPaths(paths);
        return;
      }
      setBusy(true);
      try {
        let imported = 0;
        for (const file of txtFiles) {
          const content = await file.text();
          await createNote({
            title: file.name.replace(/\.txt$/i, ""),
            content,
            source: "import_txt",
          });
          imported += 1;
        }
        onFeedback(`已导入 ${imported} 个 .txt 草稿`);
        await onImported();
      } catch (error) {
        onFeedback(errorMessage(error));
      } finally {
        setBusy(false);
      }
    },
    [importPaths, onFeedback, onImported],
  );

  useEffect(() => {
    window.__topPageTxtDrop = (paths: string[]) => {
      void importPaths(paths);
    };
    return () => {
      delete window.__topPageTxtDrop;
    };
  }, [importPaths]);

  const handlePick = async () => {
    const api = window.pywebview?.api;
    if (!api?.pick_txt_files) {
      inputRef.current?.click();
      return;
    }
    setBusy(true);
    try {
      const paths = await api.pick_txt_files();
      if (paths && paths.length > 0) {
        setBusy(false);
        await importPaths(paths);
      }
    } catch (error) {
      onFeedback(errorMessage(error));
    } finally {
      setBusy(false);
    }
  };

  const handleDrop = (event: React.DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    setDragOver(false);
    if (window.pywebview?.api) {
      // 桌面壳通过 pywebview 原生 drop 事件回传完整路径，再触发 window.__topPageTxtDrop
      return;
    }
    const files = Array.from(event.dataTransfer.files ?? []);
    void importFilesFallback(files);
  };

  return (
    <div
      id="txt-drop-zone"
      role="button"
      tabIndex={0}
      onClick={() => void handlePick()}
      onKeyDown={(event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          void handlePick();
        }
      }}
      onDragOver={(event) => {
        event.preventDefault();
        setDragOver(true);
      }}
      onDragLeave={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
          setDragOver(false);
        }
      }}
      onDrop={handleDrop}
      title="拖拽多个 .txt 文件到此处，或点击选择文件"
      className={`flex h-[38px] cursor-pointer select-none items-center gap-2 rounded border px-3 text-xs transition-colors ${
        dragOver
          ? "border-accent bg-inset text-accent"
          : "border-dashed border-line bg-card text-muted hover:border-accent hover:text-ink"
      } ${busy ? "opacity-60" : ""}`}
    >
      <span className="font-mono text-[10px] font-semibold uppercase tracking-wider">TXT</span>
      <span className="whitespace-nowrap">
        {busy ? "导入中…" : dragOver ? "松手导入 .txt" : "导入 .txt"}
      </span>
      <input
        ref={inputRef}
        type="file"
        accept=".txt,text/plain"
        multiple
        className="hidden"
        onChange={(event) => {
          const files = Array.from(event.target.files ?? []);
          event.target.value = "";
          void importFilesFallback(files);
        }}
      />
    </div>
  );
}
