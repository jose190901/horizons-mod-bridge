import { useCallback, useRef, useState } from 'react';
import type { ChangeEvent, DragEvent, KeyboardEvent } from 'react';
import { isTauri, pickJars, scanJars } from '../api';
import type { ModEntry } from '../types';

interface Props {
  /** Chamado com as entradas novas (a UI combina com as existentes). */
  onScanned: (entries: ModEntry[]) => void;
  /** Chamado quando um erro de leitura/inspecao precisa aparecer na UI. */
  onError: (message: string) => void;
  /** Mostra um aviso quando o backend esta ausente. */
  note?: string;
}

/**
 * Area de arrastar e soltar `.jar`.
 *
 * No Tauri (WebView2) o `File` do navegador NAO expoe o caminho real no
 * Windows (seguranca). Por isso o arrasto e tratado em Rust via
 * `WindowEvent::DragDrop` (ver `lib.rs`), que recebe os caminhos absolutos do
 * SO, inspeciona e emite `drop-jars` para `App.tsx`. O `onDrop`/`onPick`
 * daqui continua funcionando com `file.path` quando disponivel (ex.: em
 * navegador) e, sem caminho real, avisa em vez de mandar so o nome do arquivo
 * ao backend.
 */
export function DropZone({ onScanned, onError, note }: Props) {
  const [dragging, setDragging] = useState(false);
  const [busy, setBusy] = useState(false);
  const inputRef = useRef<HTMLInputElement | null>(null);

  /**
   * Extrai caminhos reais dos `File` recebidos. Devolve `null` quando ha
   * `.jar` sem caminho (no Tauri isso significa que o arrasto deveria ter
   * vindo pelo evento nativo, nao pelo HTML5 `drop`).
   */
  const collectPaths = useCallback(
    (files: FileList | File[]): string[] | null => {
      const out: string[] = [];
      let missingPath = false;
      for (const file of Array.from(files)) {
        if (!file.name.toLowerCase().endsWith('.jar')) {
          continue;
        }
        const maybePath = (file as File & { path?: string }).path;
        if (maybePath && maybePath.length > 0) {
          out.push(maybePath);
        } else {
          missingPath = true;
        }
      }
      if (missingPath) {
        return null;
      }
      return out;
    },
    [],
  );

  const processPaths = useCallback(
    async (paths: string[]) => {
      if (paths.length === 0) {
        onError('Nenhum arquivo .jar reconhecido no arrasto.');
        return;
      }
      setBusy(true);
      try {
        const entries = await scanJars(paths);
        onScanned(entries);
      } catch (error) {
        onError(error instanceof Error ? error.message : String(error));
      } finally {
        setBusy(false);
      }
    },
    [onError, onScanned],
  );

  const handleFiles = useCallback(
    (files: FileList | File[]) => {
      const paths = collectPaths(files);
      if (paths === null) {
        // Sem File.path (WebView2): o backend nativo trata o arrasto via
        // `WindowEvent::DragDrop` e emite `drop-jars`. Nao mandamos so o nome
        // do arquivo (geraria "jar nao encontrado").
        if (isTauri) {
          return;
        }
        // Navegador comum: `scanJars` cai no mock, que aceita o nome.
        const names: string[] = [];
        for (const file of Array.from(files)) {
          if (file.name.toLowerCase().endsWith('.jar')) {
            names.push(file.name);
          }
        }
        void processPaths(names);
        return;
      }
      void processPaths(paths);
    },
    [collectPaths, processPaths],
  );

  const onDrop = useCallback(
    (event: DragEvent<HTMLDivElement>) => {
      event.preventDefault();
      setDragging(false);
      handleFiles(event.dataTransfer.files);
    },
    [handleFiles],
  );

  const onPick = useCallback(
    (event: ChangeEvent<HTMLInputElement>) => {
      const files = event.target.files;
      if (files) {
        handleFiles(files);
      }
      event.target.value = '';
    },
    [handleFiles],
  );

  /**
   * Abre o seletor de arquivos nativo.
   *
   * No Tauri nao da para ler o caminho do `<input type=file>` (o `File.path`
   * nao existe no WebView2), entao o dialogo nativo em Rust (`pick_jars`)
   * devolve os caminhos absolutos e seguimos para a inspecao. No navegador,
   * o `<input>` continua abrindo o seletor comum (modo simulado).
   */
  const openPicker = useCallback(async () => {
    if (!isTauri) {
      inputRef.current?.click();
      return;
    }
    setBusy(true);
    try {
      const paths = await pickJars();
      if (paths.length === 0) {
        return;
      }
      const entries = await scanJars(paths);
      onScanned(entries);
    } catch (error) {
      onError(error instanceof Error ? error.message : String(error));
    } finally {
      setBusy(false);
    }
  }, [onError, onScanned]);

  return (
    <div
      className={`dropzone${dragging ? ' dropzone--active' : ''}`}
      onDragOver={(event) => {
        event.preventDefault();
        setDragging(true);
      }}
      onDragLeave={() => setDragging(false)}
      onDrop={onDrop}
      onClick={() => void openPicker()}
      role="button"
      tabIndex={0}
      onKeyDown={(event: KeyboardEvent<HTMLDivElement>) => {
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault();
          void openPicker();
        }
      }}
    >
      <input
        ref={inputRef}
        type="file"
        accept=".jar"
        multiple
        hidden
        onChange={onPick}
      />
      <div className="dropzone__icon" aria-hidden="true">
        ⬇
      </div>
      <p className="dropzone__title">
        {busy ? 'Inspecionando jars…' : 'Arraste arquivos .jar aqui'}
      </p>
      <p className="dropzone__hint">ou clique para selecionar</p>
      {note ? <p className="dropzone__note">{note}</p> : null}
    </div>
  );
}
