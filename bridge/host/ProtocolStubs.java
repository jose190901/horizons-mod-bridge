package horizons.bridge.host;

import java.util.Arrays;

/**
 * SUBSTITUTOS MANUAIS das classes que o {@code flatc --java} geraria a partir de
 * {@code docs/contracts/bridge_protocol.fbs}.
 *
 * <h2>AVISO — NAO SAO COMPATIVEIS COM FLATBUFFERS</h2>
 * <ul>
 *   <li>Estas classes <b>nao</b> tem vtables, offsets, {@code ByteBuffer} nem {@code Table}.
 *       Nenhum byte FlatBuffers e produzido ou consumido por elas.</li>
 *   <li>Elas sao <b>substitutos temporarios</b> para o esqueleto do transporte compilar e
 *       provar o enquadramento (tamanho + CRC) e o handshake.</li>
 *   <li>Quando o {@code flatc} estiver disponivel, rode
 *       {@code flatc --cpp --java --rust docs/contracts/bridge_protocol.fbs}
 *       e <b>APAGUE este arquivo</b>, usando os tipos gerados {@code horizons.bridge.*}.</li>
 * </ul>
 *
 * <h2>Codificacao provisoria (sera descartada)</h2>
 * <p>Para o handshake ter algo a transportar, {@link Hello} e {@link HelloAck} tem
 * {@code encodeProvisional()}/{@code decodeProvisional()}, em <b>texto UTF-8</b>:
 * <pre>
 *   Hello    : H|&lt;major&gt;.&lt;minor&gt;|&lt;role&gt;|&lt;session_token&gt;|&lt;minecraft_version&gt;|&lt;loader&gt;
 *   HelloAck : A|&lt;0|1&gt;|&lt;major&gt;.&lt;minor&gt;|&lt;reject_reason&gt;
 * </pre>
 * Campos textuais usam escape percent ({@code %25} para {@code %}, {@code %7C} para {@code |}).
 * Este formato e <b>identico</b> ao implementado em {@code bridge/receiver/src/proto.rs} —
 * os dois lados foram escritos casando caracter por caracter. Ainda assim, ele
 * <b>nao e estavel</b> e existe apenas para o esqueleto.
 *
 * <p>Os nomes de campos seguem o {@code .fbs} deliberadamente, para a troca pelos tipos
 * gerados ser mecanica.
 *
 * <p><b>Nao compilado</b>: {@code javac} nao esta instalado neste ambiente.
 *
 * @since 0.1.0 (esboco)
 */
public final class ProtocolStubs {

    private ProtocolStubs() {
        // agrupa os tipos; nao instanciavel
    }

    // =====================================================================
    // Constantes do protocolo
    // =====================================================================

    /** Versao major que este host implementa (ver {@code bridge_protocol.fbs}). */
    public static final int PROTOCOL_MAJOR = 1;

    /** Versao minor que este host implementa. */
    public static final int PROTOCOL_MINOR = 0;

    /** Papel deste lado no handshake (campo {@code role} de {@code Hello}). */
    public static final String ROLE_HOST = "host-java";

    /** Tamanho esperado do token de sessao em caracteres hex. */
    public static final int SESSION_TOKEN_HEX_LEN = 64;

    // =====================================================================
    // table ProtocolVersion
    // =====================================================================

    /** {@code table ProtocolVersion { major:uint16 = 1; minor:uint16 = 0; }} */
    public static final class ProtocolVersion {
        public int major = PROTOCOL_MAJOR;
        public int minor = PROTOCOL_MINOR;

        public ProtocolVersion() {
        }

        public ProtocolVersion(int major, int minor) {
            this.major = major;
            this.minor = minor;
        }

        /** {@code major} diferente = incompativel. */
        public boolean isCompatibleWith(ProtocolVersion other) {
            return other != null && this.major == other.major;
        }

        @Override
        public String toString() {
            return major + "." + minor;
        }
    }

    // =====================================================================
    // union MessageBody — discriminante numerico segue a ordem do .fbs
    // =====================================================================

    /**
     * Discriminantes dos tipos da union no {@code .fbs}. No FlatBuffers real, a
     * discriminante vale 1 para o primeiro tipo listado; {@link #NONE} e o valor "ausente".
     *
     * <p><b>Estes numeros nao sao usados na codificacao provisoria</b> (que e texto); eles
     * existem para latencia/futuro e para documentar a ordem. Com o {@code flatc}, o codigo
     * gerado define os seus proprios.
     */
    public enum BodyType {
        /** Nenhum corpo (equivale a union sem valor). */
        NONE(0),
        HELLO(1),
        HELLO_ACK(2),
        STATE_CHANGED(3),
        HEARTBEAT(4),
        WORLD_SNAPSHOT(5),
        INPUT_COMMAND(6),
        CHAT_MESSAGE(7),
        COMMAND(8),
        COMMAND_RESULT(9),
        GAME_EVENT(10),
        PROTOCOL_ERROR(11);

        private final int id;

        BodyType(int id) {
            this.id = id;
        }

        public int id() {
            return id;
        }
    }

    /**
     * {@code table Envelope { version:ProtocolVersion; body:MessageBody (required); }}.
     *
     * <p>Aqui o envelope carrega o objeto Java ja tipado (um {@link MessageBody}), o que
     * substitui a union por despacho via {@code instanceof}. Nada disto e FlatBuffers.
     */
    public static final class Envelope {
        public ProtocolVersion version = new ProtocolVersion();
        /** {@code required} no {@code .fbs}: nunca {@code null}. */
        public MessageBody body;

        public Envelope() {
        }

        public Envelope(MessageBody body) {
            if (body == null) {
                throw new IllegalArgumentException("Envelope.body e obrigatorio (required no .fbs)");
            }
            this.body = body;
        }

        public BodyType bodyType() {
            return body == null ? BodyType.NONE : body.bodyType();
        }

        @Override
        public String toString() {
            return "Envelope{v=" + version + ", body=" + bodyType() + "}";
        }
    }

    /** Superclasse dos corpos de mensagem. Corresponde a union {@code MessageBody}. */
    public abstract static class MessageBody {
        /** Discriminante deste tipo na union. */
        public abstract BodyType bodyType();
    }

    // =====================================================================
    // Handshake
    // =====================================================================

    /** {@code table Hello } — primeira mensagem, obrigatoria em ambos os sentidos. */
    public static final class Hello extends MessageBody {
        public ProtocolVersion version = new ProtocolVersion();
        /** {@code required} — "host-java" | "launcher-rust". */
        public String role;
        /** {@code required} — token de sessao emitido pelo host. */
        public String sessionToken;
        /** Ex.: "1.20.1". Vazio no esqueleto (nao ha Minecraft carregado). */
        public String minecraftVersion = "";
        /** Loader em execucao no host. Vazio no esqueleto. */
        public String loader = "";

        @Override
        public BodyType bodyType() {
            return BodyType.HELLO;
        }

        /** Formato provisorio de texto; ver javadoc da classe. */
        public byte[] encodeProvisional() {
            // `version` pode ser null em um Hello montado a mao; usa o padrao em vez de NPE.
            ProtocolVersion v = (version == null) ? new ProtocolVersion() : version;
            return ("H|" + v.major + "." + v.minor
                    + "|" + escape(role)
                    + "|" + escape(sessionToken)
                    + "|" + escape(nullToEmpty(minecraftVersion))
                    + "|" + escape(nullToEmpty(loader)))
                    .getBytes(java.nio.charset.StandardCharsets.UTF_8);
        }

        /** Inverso de {@link #encodeProvisional()}. */
        public static Hello decodeProvisional(byte[] payload) throws java.io.IOException {
            String texto = new String(payload, java.nio.charset.StandardCharsets.UTF_8);
            String[] partes = texto.split("\\|", -1);
            if (partes.length != 6) {
                // Nao ecoar o conteudo inteiro: pode conter o token.
                throw new java.io.IOException("Hello provisorio com " + partes.length
                        + " campos, esperava 6");
            }
            if (!"H".equals(partes[0])) {
                throw new java.io.IOException("Hello provisorio com tag inesperada: " + partes[0]);
            }
            ProtocolVersion v = parseVersion(partes[1], "Hello.version");
            Hello h = new Hello();
            h.version = v;
            h.role = unescape(partes[2]);
            h.sessionToken = unescape(partes[3]);
            h.minecraftVersion = unescape(partes[4]);
            h.loader = unescape(partes[5]);
            return h;
        }

        @Override
        public String toString() {
            // CUIDADO: nunca imprimir o token em log (mesmo aqui, mascaramos).
            return "Hello{v=" + version + ", role=" + role
                    + ", token=" + maskToken(sessionToken) + "}";
        }
    }

    /** {@code table HelloAck } — se {@code ok == false}, o receptor DEVE fechar o socket. */
    public static final class HelloAck extends MessageBody {
        public boolean ok = false;
        public ProtocolVersion version = new ProtocolVersion();
        public String rejectReason = "";

        @Override
        public BodyType bodyType() {
            return BodyType.HELLO_ACK;
        }

        /** Formato provisorio de texto; ver javadoc da classe. */
        public byte[] encodeProvisional() {
            ProtocolVersion v = (version == null) ? new ProtocolVersion() : version;
            return ("A|" + (ok ? "1" : "0")
                    + "|" + v.major + "." + v.minor
                    + "|" + escape(nullToEmpty(rejectReason)))
                    .getBytes(java.nio.charset.StandardCharsets.UTF_8);
        }

        /** Inverso de {@link #encodeProvisional()}. */
        public static HelloAck decodeProvisional(byte[] payload) throws java.io.IOException {
            String texto = new String(payload, java.nio.charset.StandardCharsets.UTF_8);
            String[] partes = texto.split("\\|", -1);
            if (partes.length != 4 || !"A".equals(partes[0])) {
                throw new java.io.IOException("HelloAck provisorio invalido: " + texto);
            }
            HelloAck a = new HelloAck();
            if ("1".equals(partes[1])) {
                a.ok = true;
            } else if ("0".equals(partes[1])) {
                a.ok = false;
            } else {
                throw new java.io.IOException("HelloAck.ok invalido: " + partes[1]);
            }
            a.version = parseVersion(partes[2], "HelloAck.version");
            a.rejectReason = unescape(partes[3]);
            return a;
        }

        @Override
        public String toString() {
            return "HelloAck{ok=" + ok + ", v=" + version + ", motivo=" + rejectReason + "}";
        }
    }

    // =====================================================================
    // Ciclo de vida
    // =====================================================================

    /** {@code enum HostState : byte } — valores numericos iguais aos do {@code .fbs}. */
    public enum HostState {
        Starting(0), LoadingWorld(1), Running(2), Paused(3), Stopping(4), Crashed(5), Stopped(6);

        private final int codigo;

        HostState(int codigo) {
            this.codigo = codigo;
        }

        public int codigo() {
            return codigo;
        }
    }

    /** {@code table StateChanged } */
    public static final class StateChanged extends MessageBody {
        public HostState state = HostState.Starting;
        /** Progresso [0,1] durante {@code LoadingWorld}; ignorado nos demais. */
        public float progress = 0.0f;
        public String detail = "";

        @Override
        public BodyType bodyType() {
            return BodyType.STATE_CHANGED;
        }

        @Override
        public String toString() {
            return "StateChanged{" + state + ", p=" + progress + ", " + detail + "}";
        }
    }

    /** {@code table Heartbeat } */
    public static final class Heartbeat extends MessageBody {
        /** Milissegundos desde o inicio do host Java. */
        public long uptimeMs;
        /** Ticks de jogo processados. */
        public long tickCount;
        /** Profundidade da fila de pedidos pendentes no lado Java. */
        public int pendingRequests;

        @Override
        public BodyType bodyType() {
            return BodyType.HEARTBEAT;
        }

        @Override
        public String toString() {
            return "Heartbeat{uptime=" + uptimeMs + "ms, ticks=" + tickCount
                    + ", pendentes=" + pendingRequests + "}";
        }
    }

    // =====================================================================
    // Estado do mundo
    // =====================================================================

    /** {@code table Vec3 } */
    public static final class Vec3 {
        public float x;
        public float y;
        public float z;

        public Vec3() {
        }

        public Vec3(float x, float y, float z) {
            this.x = x;
            this.y = y;
            this.z = z;
        }
    }

    /** {@code table Transform } */
    public static final class Transform {
        public Vec3 position = new Vec3();
        /** Graus. */
        public float yaw;
        public float pitch;
        /** Ex.: "minecraft:overworld". */
        public String dimension = "";
    }

    /** {@code enum ConnectionStatus : byte } */
    public enum ConnectionStatus {
        Disconnected, Connecting, Connected, Play
    }

    /** {@code table PlayerInfo } */
    public static final class PlayerInfo {
        /** {@code required} */
        public String name = "";
        public String uuid = "";
        public float health;
        /** Ex.: "minecraft:stone". */
        public String heldItem = "";
        public ConnectionStatus connection = ConnectionStatus.Disconnected;
    }

    /** {@code table WorldSnapshot } — telemetria, NAO e a fonte de verdade do jogo. */
    public static final class WorldSnapshot extends MessageBody {
        public long sequence;
        public long gameTime;
        public PlayerInfo player = new PlayerInfo();
        public Transform transform = new Transform();
        public int loadedChunkCount;
        public int entityCount;
        /** Ideal 20.0. */
        public float tps = 20.0f;

        @Override
        public BodyType bodyType() {
            return BodyType.WORLD_SNAPSHOT;
        }
    }

    // =====================================================================
    // Entrada do usuario (Rust -> Java)
    // =====================================================================

    /** {@code table InputCommand } */
    public static final class InputCommand extends MessageBody {
        public long requestId;
        public String playerUuid = "";
        /** {@code required} — "move_forward" | "attack" | "use_item" | "jump" | ... */
        public String action = "";
        /** true = pressionar/iniciar; false = soltar/finalizar. */
        public boolean pressed;
        /** [0,1] para eixos analogicos e scroll. */
        public float magnitude;

        @Override
        public BodyType bodyType() {
            return BodyType.INPUT_COMMAND;
        }

        @Override
        public String toString() {
            return "InputCommand{id=" + requestId + ", acao=" + action
                    + ", pressed=" + pressed + ", mag=" + magnitude + "}";
        }
    }

    /** {@code table ChatMessage } */
    public static final class ChatMessage extends MessageBody {
        public long requestId;
        public String playerUuid = "";
        /** {@code required} */
        public String text = "";

        @Override
        public BodyType bodyType() {
            return BodyType.CHAT_MESSAGE;
        }

        @Override
        public String toString() {
            return "ChatMessage{id=" + requestId + ", texto=" + text + "}";
        }
    }

    // =====================================================================
    // Comandos de alto nivel (Launcher -> Java)
    // =====================================================================

    /** {@code table Command } */
    public static final class Command extends MessageBody {
        public long requestId;
        /** {@code required} — "world.load" | "world.save" | "player.teleport" | ... */
        public String name = "";
        /** Argumentos serializados em JSON (mantidos como string de proposito). */
        public String argsJson = "";

        @Override
        public BodyType bodyType() {
            return BodyType.COMMAND;
        }

        @Override
        public String toString() {
            return "Command{id=" + requestId + ", nome=" + name + ", args=" + argsJson + "}";
        }
    }

    /** {@code table CommandResult } */
    public static final class CommandResult extends MessageBody {
        public long requestId;
        public boolean success;
        public String resultJson = "";
        public String errorCode = "";
        public String errorMessage = "";

        @Override
        public BodyType bodyType() {
            return BodyType.COMMAND_RESULT;
        }

        @Override
        public String toString() {
            return "CommandResult{id=" + requestId + ", ok=" + success
                    + (success ? ", resultado=" + resultJson : ", erro=" + errorCode + ": " + errorMessage)
                    + "}";
        }
    }

    // =====================================================================
    // Eventos de jogo (Java -> Rust, assincronos)
    // =====================================================================

    /** {@code table GameEvent } — assincrono; NAO carrega request_id. */
    public static final class GameEvent extends MessageBody {
        /** Monotonico por sessao; lacunas indicam perda de evento. */
        public long sequence;
        /** {@code required} — "block.break" | "entity.spawn" | "item.pickup" | ... */
        public String eventType = "";
        public String payloadJson = "";

        @Override
        public BodyType bodyType() {
            return BodyType.GAME_EVENT;
        }

        @Override
        public String toString() {
            return "GameEvent{seq=" + sequence + ", tipo=" + eventType + "}";
        }
    }

    // =====================================================================
    // Erros
    // =====================================================================

    /** {@code enum ErrorCode : short } — valores numericos iguais aos do {@code .fbs}. */
    public enum ErrorCode {
        None(0),
        ProtocolVersionMismatch(1),
        InvalidSessionToken(2),
        MalformedFrame(3),
        RequestTimeout(4),
        HostNotReady(5),
        UnknownCommand(6),
        InternalError(7);

        private final int codigo;

        ErrorCode(int codigo) {
            this.codigo = codigo;
        }

        public int codigo() {
            return codigo;
        }
    }

    /** {@code table ProtocolError } */
    public static final class ProtocolError extends MessageBody {
        public long requestId;
        public ErrorCode code = ErrorCode.None;
        public String message = "";
        /** {@code true} = o receptor pode continuar; senao fecha o socket. */
        public boolean recoverable;

        @Override
        public BodyType bodyType() {
            return BodyType.PROTOCOL_ERROR;
        }

        @Override
        public String toString() {
            return "ProtocolError{id=" + requestId + ", " + code + ", recuperavel=" + recoverable
                    + ", " + message + "}";
        }
    }

    // =====================================================================
    // Codificacao provisoria de Envelope pos-handshake (texto; sera descartada)
    // =====================================================================
    //
    // Formato IDENTICO ao de `encode_envelope_provisional`/`decode_envelope_provisional`
    // em `bridge/receiver/src/proto.rs`:
    //     E|<TYPE>|<major>.<minor>|<campo>|<campo>|...
    //   - inteiros: decimal;
    //   - bool: 1/0;
    //   - float: 8 digitos hex MAIUSCULOS (IEEE-754 bits, `f32.to_bits`);
    //   - string: entre aspas duplas, com `\` e `"` escapados por `\` e bytes fora de
    //     0x20..0x7E (inclusive UTF-8 multi-byte) como `%XX` maiusculo por byte;
    //   - tabela aninhada (PlayerInfo/Transform): string entre aspas com prefixo P| / T|.

    /**
     * Codifica um {@link Envelope} no formato provisorio de texto. {@code null} em campos
     * opcionais vira {@code ""}. E o par Java de {@code encode_envelope_provisional} do Rust.
     */
    public static byte[] encodeEnvelopeProvisional(Envelope env) {
        if (env == null || env.body == null) {
            throw new IllegalArgumentException("Envelope.body e obrigatorio");
        }
        ProtocolVersion v = (env.version == null) ? new ProtocolVersion() : env.version;
        StringBuilder sb = new StringBuilder(64);
        sb.append("E|").append(bodyTypeName(env.body)).append('|')
                .append(v.major).append('.').append(v.minor);
        MessageBody body = env.body;
        if (body instanceof StateChanged) {
            StateChanged s = (StateChanged) body;
            sb.append('|').append(s.state == null ? HostState.Starting : s.state)
                    .append('|').append(f32Hex(s.progress))
                    .append('|').append(quoted(opt(s.detail)));
        } else if (body instanceof Heartbeat) {
            Heartbeat h = (Heartbeat) body;
            sb.append('|').append(h.uptimeMs)
                    .append('|').append(h.tickCount)
                    .append('|').append(h.pendingRequests);
        } else if (body instanceof WorldSnapshot) {
            WorldSnapshot w = (WorldSnapshot) body;
            sb.append('|').append(w.sequence)
                    .append('|').append(w.gameTime)
                    .append('|').append(quoted(w.player == null ? "" : encodePlayerInfo(w.player)))
                    .append('|').append(quoted(w.transform == null ? "" : encodeTransform(w.transform)))
                    .append('|').append(w.loadedChunkCount)
                    .append('|').append(w.entityCount)
                    .append('|').append(f32Hex(w.tps));
        } else if (body instanceof InputCommand) {
            InputCommand i = (InputCommand) body;
            sb.append('|').append(i.requestId)
                    .append('|').append(quoted(opt(i.playerUuid)))
                    .append('|').append(quoted(i.action))
                    .append('|').append(i.pressed ? "1" : "0")
                    .append('|').append(f32Hex(i.magnitude));
        } else if (body instanceof ChatMessage) {
            ChatMessage c = (ChatMessage) body;
            sb.append('|').append(c.requestId)
                    .append('|').append(quoted(opt(c.playerUuid)))
                    .append('|').append(quoted(c.text));
        } else if (body instanceof Command) {
            Command c = (Command) body;
            sb.append('|').append(c.requestId)
                    .append('|').append(quoted(c.name))
                    .append('|').append(quoted(opt(c.argsJson)));
        } else if (body instanceof CommandResult) {
            CommandResult r = (CommandResult) body;
            sb.append('|').append(r.requestId)
                    .append('|').append(r.success ? "1" : "0")
                    .append('|').append(quoted(opt(r.resultJson)))
                    .append('|').append(quoted(opt(r.errorCode)))
                    .append('|').append(quoted(opt(r.errorMessage)));
        } else if (body instanceof GameEvent) {
            GameEvent e = (GameEvent) body;
            sb.append('|').append(e.sequence)
                    .append('|').append(quoted(e.eventType))
                    .append('|').append(quoted(opt(e.payloadJson)));
        } else if (body instanceof ProtocolError) {
            ProtocolError e = (ProtocolError) body;
            sb.append('|').append(e.requestId)
                    .append('|').append(e.code == null ? ErrorCode.None : e.code)
                    .append('|').append(quoted(opt(e.message)))
                    .append('|').append(e.recoverable ? "1" : "0");
        } else if (body instanceof Hello) {
            Hello h = (Hello) body;
            ProtocolVersion hv = (h.version == null) ? new ProtocolVersion() : h.version;
            sb.append('|').append(hv.major).append('.').append(hv.minor)
                    .append('|').append(quoted(h.role))
                    .append('|').append(quoted(h.sessionToken))
                    .append('|').append(quoted(h.minecraftVersion))
                    .append('|').append(quoted(h.loader));
        } else if (body instanceof HelloAck) {
            HelloAck a = (HelloAck) body;
            ProtocolVersion av = (a.version == null) ? new ProtocolVersion() : a.version;
            sb.append('|').append(a.ok ? "1" : "0")
                    .append('|').append(av.major).append('.').append(av.minor)
                    .append('|').append(quoted(opt(a.rejectReason)));
        } else {
            throw new IllegalArgumentException("MessageBody desconhecido: " + body.getClass());
        }
        return sb.toString().getBytes(java.nio.charset.StandardCharsets.UTF_8);
    }

    /** Codifica um {@code Heartbeat} como Envelope provisorio (atalho usado no laco do host). */
    public static byte[] encodeHeartbeatProvisional(Heartbeat hb) {
        Envelope env = new Envelope(hb);
        env.version = new ProtocolVersion(PROTOCOL_MAJOR, PROTOCOL_MINOR);
        return encodeEnvelopeProvisional(env);
    }

    /**
     * Decodifica a linha provisoria produzida por {@code encode_envelope_provisional}.
     *
     * @throws java.io.IOException se o texto/versao/tipo/campos nao casarem
     */
    public static Envelope decodeEnvelopeProvisional(byte[] payload) throws java.io.IOException {
        String texto = new String(payload, java.nio.charset.StandardCharsets.UTF_8);
        java.util.List<String> campos = splitPipeFields(texto);
        if (campos.size() < 3) {
            throw new java.io.IOException("Envelope provisorio com " + campos.size()
                    + " campos, esperava ao menos 3");
        }
        if (!"E".equals(campos.get(0).trim())) {
            throw new java.io.IOException("Envelope provisorio: tag inesperada " + campos.get(0));
        }
        Envelope env = new Envelope();
        env.version = parseVersion(campos.get(2), "Envelope.version");
        env.body = decodeBodyFields(campos.get(1), campos, 3);
        return env;
    }

    /** Normaliza o nome do tipo de corpo para a forma canonica PascalCase do `.fbs`. */
    private static String normalizarTipo(String tipo) {
        if (tipo == null) {
            return "";
        }
        String t = tipo.trim();
        switch (t.toUpperCase(java.util.Locale.ROOT)) {
            case "HELLO": return "Hello";
            case "HELLO_ACK": return "HelloAck";
            case "STATE_CHANGED": return "StateChanged";
            case "HEARTBEAT": return "Heartbeat";
            case "WORLD_SNAPSHOT": return "WorldSnapshot";
            case "INPUT_COMMAND": return "InputCommand";
            case "CHAT_MESSAGE": return "ChatMessage";
            case "COMMAND": return "Command";
            case "COMMAND_RESULT": return "CommandResult";
            case "GAME_EVENT": return "GameEvent";
            case "PROTOCOL_ERROR": return "ProtocolError";
            default: return t;
        }
    }

    private static String bodyTypeName(MessageBody body) {
        // O padrao provisorio (compartilhado com o Rust) usa os nomes PascalCase do `.fbs`
        // ("Heartbeat", "Hello", ...), nao os nomes dos enums Java (BodyType.HEARTBEAT).
        switch (body.bodyType()) {
            case HELLO: return "Hello";
            case HELLO_ACK: return "HelloAck";
            case STATE_CHANGED: return "StateChanged";
            case HEARTBEAT: return "Heartbeat";
            case WORLD_SNAPSHOT: return "WorldSnapshot";
            case INPUT_COMMAND: return "InputCommand";
            case CHAT_MESSAGE: return "ChatMessage";
            case COMMAND: return "Command";
            case COMMAND_RESULT: return "CommandResult";
            case GAME_EVENT: return "GameEvent";
            case PROTOCOL_ERROR: return "ProtocolError";
        }
        return body.bodyType().name();
    }

    private static MessageBody decodeBodyFields(String tipo, java.util.List<String> c, int base)
            throws java.io.IOException {
        int n = c.size() - base;
        // Aceita tanto o nome canonico ("Heartbeat") quanto o nome do enum Java ("HEARTBEAT"),
        // para tolerar peers que sigam o `.fbs` de qualquer forma.
        String tipoNorm = normalizarTipo(tipo);
        switch (tipoNorm) {
            case "Heartbeat": {
                if (n != 3) throw new java.io.IOException("Heartbeat provisorio com " + n + " campos");
                Heartbeat h = new Heartbeat();
                h.uptimeMs = parseLong(c.get(base));
                h.tickCount = parseLong(c.get(base + 1));
                h.pendingRequests = (int) parseLong(c.get(base + 2));
                return h;
            }
            case "StateChanged": {
                if (n != 3) throw new java.io.IOException("StateChanged provisorio com " + n + " campos");
                StateChanged s = new StateChanged();
                s.state = HostState.valueOf(c.get(base).trim());
                s.progress = parseF32Hex(c.get(base + 1));
                s.detail = unquote(c.get(base + 2));
                return s;
            }
            case "WorldSnapshot": {
                if (n != 7) throw new java.io.IOException("WorldSnapshot provisorio com " + n + " campos");
                WorldSnapshot w = new WorldSnapshot();
                w.sequence = parseLong(c.get(base));
                w.gameTime = parseLong(c.get(base + 1));
                String ptxt = unquote(c.get(base + 2));
                w.player = ptxt.isEmpty() ? null : decodePlayerInfo(ptxt);
                String ttxt = unquote(c.get(base + 3));
                w.transform = ttxt.isEmpty() ? null : decodeTransform(ttxt);
                w.loadedChunkCount = (int) parseLong(c.get(base + 4));
                w.entityCount = (int) parseLong(c.get(base + 5));
                w.tps = parseF32Hex(c.get(base + 6));
                return w;
            }
            case "InputCommand": {
                if (n != 5) throw new java.io.IOException("InputCommand provisorio com " + n + " campos");
                InputCommand i = new InputCommand();
                i.requestId = parseLong(c.get(base));
                i.playerUuid = unquote(c.get(base + 1));
                i.action = unquote(c.get(base + 2));
                i.pressed = parseBool(c.get(base + 3));
                i.magnitude = parseF32Hex(c.get(base + 4));
                return i;
            }
            case "ChatMessage": {
                if (n != 3) throw new java.io.IOException("ChatMessage provisorio com " + n + " campos");
                ChatMessage m = new ChatMessage();
                m.requestId = parseLong(c.get(base));
                m.playerUuid = unquote(c.get(base + 1));
                m.text = unquote(c.get(base + 2));
                return m;
            }
            case "Command": {
                if (n != 3) throw new java.io.IOException("Command provisorio com " + n + " campos");
                Command cmd = new Command();
                cmd.requestId = parseLong(c.get(base));
                cmd.name = unquote(c.get(base + 1));
                cmd.argsJson = unquote(c.get(base + 2));
                return cmd;
            }
            case "CommandResult": {
                if (n != 5) throw new java.io.IOException("CommandResult provisorio com " + n + " campos");
                CommandResult r = new CommandResult();
                r.requestId = parseLong(c.get(base));
                r.success = parseBool(c.get(base + 1));
                r.resultJson = unquote(c.get(base + 2));
                r.errorCode = unquote(c.get(base + 3));
                r.errorMessage = unquote(c.get(base + 4));
                return r;
            }
            case "GameEvent": {
                if (n != 3) throw new java.io.IOException("GameEvent provisorio com " + n + " campos");
                GameEvent e = new GameEvent();
                e.sequence = parseLong(c.get(base));
                e.eventType = unquote(c.get(base + 1));
                e.payloadJson = unquote(c.get(base + 2));
                return e;
            }
            case "ProtocolError": {
                if (n != 4) throw new java.io.IOException("ProtocolError provisorio com " + n + " campos");
                ProtocolError e = new ProtocolError();
                e.requestId = parseLong(c.get(base));
                e.code = ErrorCode.valueOf(c.get(base + 1).trim());
                e.message = unquote(c.get(base + 2));
                e.recoverable = parseBool(c.get(base + 3));
                return e;
            }
            case "Hello": {
                if (n != 5) throw new java.io.IOException("Hello provisorio com " + n + " campos");
                Hello h = new Hello();
                h.version = parseVersion(c.get(base), "Hello.version");
                h.role = unquote(c.get(base + 1));
                h.sessionToken = unquote(c.get(base + 2));
                h.minecraftVersion = unquote(c.get(base + 3));
                h.loader = unquote(c.get(base + 4));
                return h;
            }
            case "HelloAck": {
                if (n != 3) throw new java.io.IOException("HelloAck provisorio com " + n + " campos");
                HelloAck a = new HelloAck();
                a.ok = parseBool(c.get(base));
                a.version = parseVersion(c.get(base + 1), "HelloAck.version");
                a.rejectReason = unquote(c.get(base + 2));
                return a;
            }
            default:
                throw new java.io.IOException("message body provisorio desconhecido: " + tipo);
        }
    }

    private static String encodePlayerInfo(PlayerInfo p) {
        return "P|" + quoted(p.name) + "|" + quoted(opt(p.uuid)) + "|" + f32Hex(p.health)
                + "|" + quoted(opt(p.heldItem)) + "|"
                + (p.connection == null ? ConnectionStatus.Disconnected : p.connection);
    }

    private static PlayerInfo decodePlayerInfo(String txt) throws java.io.IOException {
        java.util.List<String> c = splitPipeFields(txt);
        if (c.size() != 6 || !"P".equals(c.get(0))) {
            throw new java.io.IOException("PlayerInfo provisorio invalido");
        }
        PlayerInfo p = new PlayerInfo();
        p.name = unquote(c.get(1));
        p.uuid = unquote(c.get(2));
        p.health = parseF32Hex(c.get(3));
        p.heldItem = unquote(c.get(4));
        p.connection = ConnectionStatus.valueOf(c.get(5).trim());
        return p;
    }

    private static String encodeTransform(Transform t) {
        String pos = "";
        if (t.position != null) {
            pos = f32Hex(t.position.x) + "," + f32Hex(t.position.y) + "," + f32Hex(t.position.z);
        }
        return "T|" + quoted(pos) + "|" + f32Hex(t.yaw) + "|" + f32Hex(t.pitch)
                + "|" + quoted(opt(t.dimension));
    }

    private static Transform decodeTransform(String txt) throws java.io.IOException {
        java.util.List<String> c = splitPipeFields(txt);
        if (c.size() != 5 || !"T".equals(c.get(0))) {
            throw new java.io.IOException("Transform provisorio invalido");
        }
        Transform t = new Transform();
        String posTxt = unquote(c.get(1));
        if (posTxt.isEmpty()) {
            t.position = null;
        } else {
            String[] xyz = posTxt.split(",", -1);
            if (xyz.length != 3) throw new java.io.IOException("Transform.position invalida");
            t.position = new Vec3(parseF32Hex(xyz[0]), parseF32Hex(xyz[1]), parseF32Hex(xyz[2]));
        }
        t.yaw = parseF32Hex(c.get(2));
        t.pitch = parseF32Hex(c.get(3));
        t.dimension = unquote(c.get(4));
        return t;
    }

    private static String opt(String s) {
        return s == null ? "" : s;
    }

    /** Aspas duplas + escapes identicos a `quoted()` do Rust. */
    private static String quoted(String s) {
        String v = (s == null) ? "" : s;
        StringBuilder sb = new StringBuilder(v.length() + 2);
        sb.append('"');
        for (int i = 0; i < v.length(); i++) {
            char ch = v.charAt(i);
            if (ch == '\\') {
                sb.append("\\\\");
            } else if (ch == '"') {
                sb.append("\\\"");
            } else if (ch >= 0x20 && ch <= 0x7E) {
                sb.append(ch);
            } else {
                // Byte a byte em UTF-8: identico ao `for b in s.bytes()` do Rust.
                byte[] bytes = String.valueOf(ch).getBytes(java.nio.charset.StandardCharsets.UTF_8);
                for (byte b : bytes) {
                    sb.append(String.format("%%%02X", b & 0xFF));
                }
            }
        }
        sb.append('"');
        return sb.toString();
    }

    private static String unquote(String s) throws java.io.IOException {
        String t = s.trim();
        if (t.length() < 2 || t.charAt(0) != '"' || t.charAt(t.length() - 1) != '"') {
            throw new java.io.IOException("string provisoria nao esta entre aspas");
        }
        String inner = t.substring(1, t.length() - 1);
        java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream(inner.length());
        int i = 0;
        while (i < inner.length()) {
            char ch = inner.charAt(i);
            if (ch == '\\') {
                if (i + 1 >= inner.length()) throw new java.io.IOException("escape truncado");
                char nxt = inner.charAt(i + 1);
                if (nxt == '\\') {
                    out.write('\\');
                } else if (nxt == '"') {
                    out.write('"');
                } else {
                    throw new java.io.IOException("escape desconhecido: \\" + nxt);
                }
                i += 2;
            } else if (ch == '%' && i + 2 < inner.length()) {
                int hi = Character.digit(inner.charAt(i + 1), 16);
                int lo = Character.digit(inner.charAt(i + 2), 16);
                if (hi < 0 || lo < 0) throw new java.io.IOException("escape %XX invalido");
                out.write((hi << 4) | lo);
                i += 3;
            } else if (ch <= 0x7F) {
                out.write(ch);
                i++;
            } else {
                // Texto literal fora de ASCII (o lado Rust trabalha em bytes; aceitamos UTF-8).
                byte[] bytes = String.valueOf(ch).getBytes(java.nio.charset.StandardCharsets.UTF_8);
                out.write(bytes, 0, bytes.length);
                i++;
            }
        }
        return new String(out.toByteArray(), java.nio.charset.StandardCharsets.UTF_8);
    }

    /** Quebra nos `|` de nivel superior, respeitando `"..."` com `\\`/`\"`. */
    private static java.util.List<String> splitPipeFields(String texto) throws java.io.IOException {
        java.util.List<String> campos = new java.util.ArrayList<>();
        StringBuilder atual = new StringBuilder();
        boolean emAspas = false;
        int i = 0;
        while (i < texto.length()) {
            char ch = texto.charAt(i);
            if (emAspas && ch == '\\') {
                if (i + 1 >= texto.length()) throw new java.io.IOException("escape truncado dentro de aspas");
                atual.append(ch).append(texto.charAt(i + 1));
                i += 2;
                continue;
            }
            if (ch == '"') {
                emAspas = !emAspas;
                atual.append(ch);
            } else if (ch == '|' && !emAspas) {
                campos.add(atual.toString());
                atual.setLength(0);
            } else {
                atual.append(ch);
            }
            i++;
        }
        if (emAspas) throw new java.io.IOException("aspas nao fechadas");
        campos.add(atual.toString());
        return campos;
    }

    private static boolean parseBool(String s) throws java.io.IOException {
        String t = s.trim();
        if ("1".equals(t)) return true;
        if ("0".equals(t)) return false;
        throw new java.io.IOException("bool provisorio invalido: " + s);
    }

    private static String f32Hex(float v) {
        return String.format("%08X", Float.floatToRawIntBits(v));
    }

    private static float parseF32Hex(String s) throws java.io.IOException {
        try {
            return Float.intBitsToFloat((int) Long.parseLong(s.trim(), 16));
        } catch (NumberFormatException e) {
            throw new java.io.IOException("float f32 provisorio invalido: " + s);
        }
    }

    private static long parseLong(String s) throws java.io.IOException {
        try {
            return Long.parseLong(s.trim());
        } catch (NumberFormatException e) {
            throw new java.io.IOException("inteiro provisorio invalido: " + s);
        }
    }

    // =====================================================================
    // Utilitarios de escape do formato provisorio
    // =====================================================================

    /**
     * Escape percent para os campos de texto do formato provisorio: {@code %} -> {@code %25}
     * e {@code |} -> {@code %7C}. Identico ao {@code escape()} de
     * {@code bridge/receiver/src/proto.rs}.
     */
    static String escape(String s) {
        if (s == null) {
            return "";
        }
        StringBuilder sb = new StringBuilder(s.length());
        for (int i = 0; i < s.length(); i++) {
            char ch = s.charAt(i);
            if (ch == '%') {
                sb.append("%25");
            } else if (ch == '|') {
                sb.append("%7C");
            } else {
                sb.append(ch);
            }
        }
        return sb.toString();
    }

    /**
     * Inverso de {@link #escape}. {@code %XX} malformado fica literal (conservador).
     * Aceita apenas pares hex de dois digitos, como o lado Rust.
     */
    static String unescape(String s) {
        if (s == null) {
            return "";
        }
        StringBuilder sb = new StringBuilder(s.length());
        int i = 0;
        while (i < s.length()) {
            char ch = s.charAt(i);
            if (ch == '%' && i + 2 < s.length()) {
                char h1 = s.charAt(i + 1);
                char h2 = s.charAt(i + 2);
                int hi = Character.digit(h1, 16);
                int lo = Character.digit(h2, 16);
                if (hi >= 0 && lo >= 0) {
                    sb.append((char) ((hi << 4) | lo));
                    i += 3;
                    continue;
                }
            }
            sb.append(ch);
            i++;
        }
        return sb.toString();
    }

    /** Parses "major.minor" ou lanca {@link java.io.IOException}. */
    static ProtocolVersion parseVersion(String texto, String campo) throws java.io.IOException {
        int ponto = texto.indexOf('.');
        if (ponto <= 0 || ponto >= texto.length() - 1) {
            throw new java.io.IOException(campo + " invalida: " + texto);
        }
        try {
            int major = Integer.parseInt(texto.substring(0, ponto).trim());
            int minor = Integer.parseInt(texto.substring(ponto + 1).trim());
            return new ProtocolVersion(major, minor);
        } catch (NumberFormatException e) {
            throw new java.io.IOException(campo + " invalida: " + texto);
        }
    }

    private static String nullToEmpty(String s) {
        return s == null ? "" : s;
    }

    /** Mascara o token para log: 8 primeiros + "..." + 4 ultimos. Nunca logue o token inteiro. */
    public static String maskToken(String token) {
        if (token == null) {
            return "(null)";
        }
        if (token.length() <= 12) {
            return "***";
        }
        return token.substring(0, 8) + "..." + token.substring(token.length() - 4);
    }

    /** Comparacao de tempo constante para tokens (evita timing side-channel trivial). */
    public static boolean tokenEquals(String esperado, String recebido) {
        if (esperado == null || recebido == null) {
            return false;
        }
        byte[] a = esperado.getBytes(java.nio.charset.StandardCharsets.US_ASCII);
        byte[] b = recebido.getBytes(java.nio.charset.StandardCharsets.US_ASCII);
        // MessageDigest.isEqual e documentado como tempo constante para arrays de mesmo tamanho.
        // Ele tambem compara o tamanho: um token de tamanho diferente vaza apenas o tamanho.
        return java.security.MessageDigest.isEqual(a, b);
    }

    /** Resumo do estado provisorio, util para o `main` de autoteste. */
    public static String describe() {
        return "ProtocolStubs: substitute manual de flatc (NAO e FlatBuffers). Tipos: "
                + Arrays.toString(new Object[] {"Hello", "HelloAck", "StateChanged", "Heartbeat",
                "WorldSnapshot", "InputCommand", "ChatMessage", "Command", "CommandResult",
                "GameEvent", "ProtocolError"})
                + "; versao " + PROTOCOL_MAJOR + "." + PROTOCOL_MINOR;
    }
}
