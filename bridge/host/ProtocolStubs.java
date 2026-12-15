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
