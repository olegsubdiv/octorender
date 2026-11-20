export interface NativeApi {
  pick_files: () => Promise<string[] | null>;
  open_path: (path: string) => Promise<void>;
  // B10 «Последний кадр»: открыть path конкретным приложением app (например,
  // settings.viewer_app) вместо системного ассоциированного
  open_with: (app: string, path: string) => Promise<void>;
}

declare global {
  interface Window { pywebview?: { api: NativeApi } }
}

export const native = (): NativeApi | null => window.pywebview?.api ?? null;
