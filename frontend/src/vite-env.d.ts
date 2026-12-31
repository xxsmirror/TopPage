/// <reference types="vite/client" />

interface PywebviewApi {
  open_pin_window?: (noteId: number) => Promise<unknown>;
  close_pin_window?: (noteId: number) => Promise<unknown>;
  pick_txt_files?: () => Promise<string[]>;
}

interface Window {
  pywebview?: {
    api?: PywebviewApi;
  };
  __topPageTxtDrop?: (paths: string[]) => void;
}
