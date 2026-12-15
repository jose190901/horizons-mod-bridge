import { useCallback, useRef, useState } from 'react';
import type { ChangeEvent, DragEvent, KeyboardEvent } from 'react';
import { scanJars } from '../api';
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
 * No Tauri, o `File` do navegador NAO expoe o caminho real no Windows
 * (seguranca). Enquanto o plugin-dialog nao for adicionado, usamos
 * `file.path` quando o runtime injeta esse campo; caso contrario so o nome e
 * enviado e o backend responde com erro claro (jar nao encontrado).
 */
export function DropZone({ onScanned, onError, note }: Props) {
  const [dragging, setDragging] = useState(false);
  const [busy, setBusy] = useState(false);
  const inputRef = useRef<HTMLInputElement | null>(null);

  const collectPaths = useCallback(
    (files: FileList | File[]): string[] => {
      const out: string[] = [];
      for (const file of Array.from(files)) {
        if (!file.name.toLowerCase().endsWith('.jar')) {
          continue;
        }
        const maybePath = (file as File & { path?: string }).path;
        out.push(maybePath && maybePath.length > 0 ? maybePath : file.name);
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

  const onDrop = useCallback(
    (event: DragEvent<HTMLDivElement>) => {
      event.preventDefault();
      setDragging(false);
      void processPaths(collectPaths(event.dataTransfer.files));
    },
    [collectPaths, processPaths],
  );

  const onPick = useCallback(
    (event: ChangeEvent<HTMLInputElement>) => {
      const files = event.target.files;
      if (files) {
        void processPaths(collectPaths(files));
      }
      event.target.value = '';
    },
    [collectPaths, processPaths],
  );

  return (
    <div
      className={`dropzone${dragging ? ' dropzone--active' : ''}`}
      onDragOver={(event) => {
        event.preventDefault();
        setDragging(true);
      }}
      onDragLeave={() => setDragging(false)}
      onDrop={onDrop}
      onClick={() => inputRef.current?.click()}
      role="button"
      tabIndex={0}
      onKeyDown={(event: KeyboardEvent<HTMLDivElement>) => {
        if (event.key === 'Enter' || event.key === ' ') {
          inputRef.current?.click();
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
