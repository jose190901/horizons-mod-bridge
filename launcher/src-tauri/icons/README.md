# Ícones do launcher

## Estado atual

Os arquivos de ícone deste diretório são **placeholders gerados por script**
(`generate_placeholder_icons.py`, usando Pillow), não os ícones finais do
projeto:

| Arquivo          | Tamanho  | Uso                                  |
| ---------------- | -------- | ------------------------------------ |
| `32x32.png`      | 32×32    | janela/taskbar (Windows), `tauri.conf.json` |
| `128x128.png`    | 128×128  | `tauri.conf.json`                    |
| `128x128@2x.png` | 256×256  | `tauri.conf.json`                    |
| `icon.png`       | 512×512  | ícone-fonte                          |
| `icon-256.png`   | 256×256  | reserva                              |
| `icon.ico`       | 16–256px | executável do Windows (`bundle.icon`) |

Eles existem porque **o build do Tauri exige ícones** — sem eles o
`tauri_build`/`tauri bundle` falha. Foram gerados para que o repositório já
esteja consistente, não porque sejam bonitos.

## Como regenerar os ícones oficiais

O jeito correto é o CLI do Tauri, a partir de um PNG quadrado de 1024×1024
com transparência (o "master"):

```powershell
# instale o CLI (uma vez)
cargo install tauri-cli --version "^2" --locked

# dentro de launcher/
cargo tauri icon caminho\para\master.png
```

`cargo tauri icon` regrava este diretório com todos os formatos que o Tauri v2
espera (incluindo `icon.ico`, `Square*Logo.png` e os ícones de
Android/iOS, se solicitados). Ele também atualiza/complementa a lista em
`tauri.conf.json`.

Se quiser apenas regenerar os placeholders:

```powershell
python launcher\src-tauri\icons\generate_placeholder_icons.py
```

## Nota de honestidade

Os placeholders **não** foram validados visualmente em uma build real do
Tauri: `cargo` e rede não estavam disponíveis no ambiente onde foram gerados.
O que **foi** verificado: os arquivos são PNG/ICO válidos (abertos e
revalidados com Pillow), têm as dimensões declaradas e o `.ico` contém os 7
tamanhos listados acima.
