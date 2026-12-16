package horizons.bridge.host;

import java.io.BufferedInputStream;
import java.io.BufferedOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.io.PrintStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.SocketTimeoutException;
import java.security.SecureRandom;
import java.util.HexFormat;

/**
 * HOST Java da ponte Horizons — processo headless, sem GUI.
 *
 * <h2>O que este programa faz</h2>
 * <ol>
 *   <li>Gera um token de sessao (32 bytes aleatorios, 64 caracteres hex).</li>
 *   <li>Da {@code bind} em {@code 127.0.0.1} com porta efemera ({@code porta = 0}).</li>
 *   <li>Imprime <b>exatamente uma linha</b> no {@code stdout}:
 *       {@code HORIZONS-BRIDGE-READY {"port":N,"token":"<hex>"}}.</li>
 *   <li>Aceita <b>um</b> cliente e roda o laco de leitura/escrita com enquadramento
 *       {@code [u32 LE len][payload][u32 LE crc32]} ({@link FrameCodec}).</li>
 *   <li>Faz o handshake {@code Hello}/{@code HelloAck} (codificacao <b>provisoria</b> de texto).</li>
 *   <li>Encerra de forma graciosa no EOF ou em erro fatal.</li>
 * </ol>
 *
 * <h2>O que este programa NAO faz (esqueleto)</h2>
 * <ul>
 *   <li><b>Nao carrega o Minecraft.</b> Nao ha classes do jogo, nao ha tiles, nao ha mundo.
 *       Veja {@code README.md} no mesmo diretorio.</li>
 *   <li><b>Nao integra com Fabric/NeoForge.</b> Isso exige lancar o host dentro de um dev
 *       launch do loader — impossivel neste ambiente (sem JDK, sem Minecraft, sem rede).</li>
 *   <li><b>Nao serializa FlatBuffers.</b> {@code ProtocolStubs} so tem POJOs + texto provisorio.</li>
 *   <li>Nao ha thread de heartbeat ainda (ver TODO no metodo {@link #runReadLoop}).</li>
 * </ul>
 *
 * <h2>Argumentos</h2>
 * <pre>
 *   --world &lt;dir&gt;       diretorio do mundo (opcional; e apenas registrado no log hoje)
 *   --loader &lt;nome&gt;     "fabric" | "neoforge" | "none" (padrao: "none")
 *   --help              mostra esta ajuda
 * </pre>
 *
 * <h2>Como compilar e rodar (quando houver JDK 17+)</h2>
 * <pre>
 *   javac -d out *.java
 *   java -cp out horizons.bridge.host.HorizonsHost --loader none --world ./mundo
 * </pre>
 *
 * <p><b>Nao compilado neste ambiente</b> ({@code javac} ausente). Escrito com recursos
 * conservadores do JDK 17.
 *
 * @since 0.1.0 (esboco)
 */
public final class HorizonsHost {

    // ---------------------------------------------------------------------
    // Constantes de tempo (ver docs/contracts/bridge_transport.md secao 6)
    // ---------------------------------------------------------------------

    /** Prefixo exato da linha READY no stdout. */
    public static final String READY_PREFIX = "HORIZONS-BRIDGE-READY ";

    /** Tokens de sessao: 32 bytes. */
    private static final int TOKEN_BYTES = 32;

    /** Timeout para aceitar o cliente (ms). */
    private static final int ACCEPT_TIMEOUT_MS = 30_000;

    /** Timeout do handshake: do accept ao Hello completo (ms). */
    private static final int HANDSHAKE_TIMEOUT_MS = 5_000;

    /**
     * Timeout nominal de leitura do contrato (ms). O laco pos-handshake nao bloqueia
     * por todo esse tempo: usa {@link #READ_POLL_MS} para acordar e (a) enviar Heartbeat
     * do host no {@code HEARTBEAT_INTERVAL_MS} mesmo enquanto o cliente fala e (b) medir
     * ociosidade do cliente em {@code HEARTBEAT_TIMEOUT_MS}.
     */
    public static final int READ_TIMEOUT_MS = 5_000;

    /**
     * Periodo de polling de leitura no laco pos-handshake (ms). Como o intervalo de
     * heartbeat e 1000 ms, pollamos mais fino que o timeout do contrato.
     */
    private static final int READ_POLL_MS = 250;

    /** Intervalo de heartbeat (ms). O laco de leitura envia Heartbeat neste ritmo. */
    public static final int HEARTBEAT_INTERVAL_MS = 1_000;

    /** Timeout de heartbeat (ms). */
    public static final int HEARTBEAT_TIMEOUT_MS = 5_000;

    // ---------------------------------------------------------------------
    // Estado
    // ---------------------------------------------------------------------

    private final String token;
    private final long inicioMs = System.currentTimeMillis();
    private final String worldDir;
    private final String loaderName;

    /** Stream de log (stderr por padrao: o stdout e reservado para a linha READY). */
    private final PrintStream log;

    private HorizonsHost(String worldDir, String loaderName, PrintStream log) {
        this.worldDir = worldDir;
        this.loaderName = loaderName;
        this.log = log;
        this.token = gerarToken();
    }

    // ---------------------------------------------------------------------
    // main
    // ---------------------------------------------------------------------

    /**
     * Ponto de entrada.
     *
     * @param args ver javadoc da classe
     */
    public static void main(String[] args) {
        // ATENCAO: o stdout carrega a linha READY e mais nada. Todo log vai para stderr.
        // Guardamos uma referencia ao stdout cru antes de qualquer redirecionamento.
        PrintStream stdout = System.out;
        PrintStream stderr = System.err;

        String worldDir = null;
        String loader = "none";

        for (int i = 0; i < args.length; i++) {
            String a = args[i];
            if ("--help".equals(a) || "-h".equals(a)) {
                imprimirAjuda(stdout);
                return;
            } else if ("--world".equals(a)) {
                if (i + 1 >= args.length) {
                    erroUso(stderr, "--world exige um diretorio");
                    return;
                }
                worldDir = args[++i];
            } else if ("--loader".equals(a)) {
                if (i + 1 >= args.length) {
                    erroUso(stderr, "--loader exige um nome");
                    return;
                }
                loader = args[++i];
            } else {
                erroUso(stderr, "argumento desconhecido: " + a);
                return;
            }
        }

        HorizonsHost host = new HorizonsHost(worldDir, loader, stderr);
        int codigoSaida;
        try {
            codigoSaida = host.executar(stdout);
        } catch (Throwable t) {
            // Nunca deixar vazar stack trace no stdout.
            t.printStackTrace(stderr);
            codigoSaida = 70; // EX_SOFTWARE
        }
        stderr.flush();
        stdout.flush();
        System.exit(codigoSaida);
    }

    private static void imprimirAjuda(PrintStream out) {
        out.println("Uso: java horizons.bridge.host.HorizonsHost [--world <dir>] [--loader <nome>]");
        out.println("  --world <dir>   diretorio do mundo (apenas registrado no log hoje)");
        out.println("  --loader <nome> fabric | neoforge | none (padrao: none)");
        out.println("Nao carrega Minecraft: e um esboco de transporte (ver README.md).");
        out.flush();
    }

    private static void erroUso(PrintStream err, String msg) {
        err.println("ERRO: " + msg);
        err.println("Use --help para a lista de argumentos.");
    }

    // ---------------------------------------------------------------------
    // Fluxo principal
    // ---------------------------------------------------------------------

    /**
     * Sobe o servidor, imprime READY, atende um cliente e retorna o codigo de saida.
     *
     * @param stdout stream reservado para a linha READY
     * @return codigo de saida do processo (0 = ok)
     */
    int executar(PrintStream stdout) {
        log.printf("[host] Horizons host iniciado (loader=%s, world=%s)%n",
                loaderName, worldDir == null ? "(nenhum)" : worldDir);
        if (!"none".equals(loaderName)) {
            log.printf("[host] AVISO: loader=%s pedido, mas esta compilacao NAO carrega o jogo;"
                    + " o nome e apenas registrado.%n", loaderName);
        }

        // try-with-resources garante fechamento do ServerSocket em qualquer saida.
        try (ServerSocket servidor = novaServerSocket()) {
            int porta = servidor.getLocalPort();

            // Linha READY: exatamente uma, com flush imediato.
            String linha = READY_PREFIX
                    + "{\"port\":" + porta + ",\"token\":\"" + token + "\"}";
            stdout.println(linha);
            stdout.flush();
            log.printf("[host] READY na porta %d (token mascarado: %s)%n",
                    porta, ProtocolStubs.maskToken(token));

            // Aceita UM cliente, com timeout.
            servidor.setSoTimeout(ACCEPT_TIMEOUT_MS);
            Socket cliente;
            try {
                cliente = servidor.accept();
            } catch (SocketTimeoutException e) {
                log.printf("[host] nenhum cliente em %d ms; encerrando%n", ACCEPT_TIMEOUT_MS);
                return 3;
            }

            log.printf("[host] cliente conectado: %s%n", cliente.getRemoteSocketAddress());

            // Nota: aceitamos o PRIMEIRO cliente e validamos o token no Hello. Se ele falhar,
            // encerramos (nao voltamos ao accept). Ver threat model em bridge_transport.md secao 3.
            int codigo;
            try (Socket s = cliente) {
                codigo = atenderCliente(s);
            }
            return codigo;

        } catch (IOException e) {
            log.println("[host] erro de I/O no servidor: " + e.getMessage());
            e.printStackTrace(log);
            return 1;
        }
    }

    /**
     * Cria o {@link ServerSocket} ligado explicitamente a IPv4 loopback {@code 127.0.0.1},
     * porta efemera.
     *
     * <p>Nao usamos {@code new ServerSocket(0)} porque o overload sem endereco pode acabar
     * ligando em {@code 0.0.0.0}. O bind explicito em {@code 127.0.0.1} e o contrato.
     *
     * @return socket servidor ja ligado
     * @throws IOException se o bind falhar
     */
    private static ServerSocket novaServerSocket() throws IOException {
        ServerSocket servidor = new ServerSocket();
        try {
            InetAddress loopbackV4 = InetAddress.getByName("127.0.0.1");
            // bind(endereco, porta=0) -> porta efemera escolhida pelo SO, so em loopback.
            servidor.bind(new InetSocketAddress(loopbackV4, 0), 1 /* backlog: um cliente */);
            return servidor;
        } catch (IOException e) {
            // Fechamento de melhor esforco antes de propagar.
            try {
                servidor.close();
            } catch (IOException ignorado) {
                // nada a fazer
            }
            throw e;
        } catch (RuntimeException e) {
            // Ex.: SecurityException. Fecha e propaga.
            try {
                servidor.close();
            } catch (IOException ignorado) {
                // nada a fazer
            }
            throw e;
        }
    }

    // ---------------------------------------------------------------------
    // Atendimento de um cliente
    // ---------------------------------------------------------------------

    /**
     * Handshake + laco de leitura de um cliente.
     *
     * @param socket conexao aceita
     * @throws IOException em erro fatal de socket (o chamador loga)
     */
    private int atenderCliente(Socket socket) throws IOException {
        socket.setTcpNoDelay(true);
        socket.setSoTimeout(HANDSHAKE_TIMEOUT_MS);

        InputStream entrada = new BufferedInputStream(socket.getInputStream(), 64 * 1024);
        OutputStream saida = new BufferedOutputStream(socket.getOutputStream(), 64 * 1024);

        // ---------------- Passo 1: Hello ----------------
        byte[] payloadHello;
        try {
            payloadHello = FrameCodec.readFrameOrNull(entrada);
        } catch (IOException e) {
            log.println("[host] frame invalido antes do Hello: " + e.getMessage());
            return 6; // fecha pelo try-with-resources do chamador (o socket e o recurso)
        }
        if (payloadHello == null) {
            log.println("[host] cliente fechou antes de enviar Hello");
            return 6;
        }

        ProtocolStubs.Hello hello;
        try {
            hello = ProtocolStubs.Hello.decodeProvisional(payloadHello);
        } catch (IOException e) {
            log.println("[host] Hello malformado: " + e.getMessage());
            enviarAckRecusado(saida, "malformed");
            return 4;
        }
        log.println("[host] Hello recebido: " + hello);

        // ---------------- Passo 2: validacoes ----------------
        // 2a) versao major
        if (hello.version == null || hello.version.major != ProtocolStubs.PROTOCOL_MAJOR) {
            log.printf("[host] versao incompativel: %s (local %d.%d)%n",
                    hello.version, ProtocolStubs.PROTOCOL_MAJOR, ProtocolStubs.PROTOCOL_MINOR);
            enviarAckRecusado(saida, "major");
            return 4;
        }
        // 2b) token de sessao (comparacao de tempo constante)
        if (!ProtocolStubs.tokenEquals(this.token, hello.sessionToken)) {
            // NAO logar o token recebido.
            log.println("[host] token de sessao invalido; recusando e fechando");
            enviarAckRecusado(saida, "token");
            return 4;
        }
        // 2c) papel
        if (hello.role == null || hello.role.isEmpty()) {
            log.println("[host] Hello sem role obrigatorio");
            enviarAckRecusado(saida, "role");
            return 4;
        }

        // ---------------- Passo 3: HelloAck ----------------
        ProtocolStubs.HelloAck ack = new ProtocolStubs.HelloAck();
        ack.ok = true;
        ack.version = new ProtocolStubs.ProtocolVersion(
                ProtocolStubs.PROTOCOL_MAJOR, ProtocolStubs.PROTOCOL_MINOR);
        ack.rejectReason = "";
        FrameCodec.writeFrame(saida, ack.encodeProvisional());
        saida.flush();
        log.println("[host] HelloAck ok enviado; entrando no laco de mensagens");

        // ---------------- Passo 4: laco ----------------
        socket.setSoTimeout(READ_POLL_MS);
        runReadLoop(entrada, saida);
        return 0;
    }

    /**
     * Envia um {@code HelloAck} de recusa e faz flush. O chamador fecha o socket.
     *
     * @param saida fluxo de saida
     * @param motivo motivo curto ("token", "major", ...)
     * @throws IOException se a escrita falhar
     */
    private void enviarAckRecusado(OutputStream saida, String motivo) throws IOException {
        ProtocolStubs.HelloAck ack = new ProtocolStubs.HelloAck();
        ack.ok = false;
        ack.version = new ProtocolStubs.ProtocolVersion(
                ProtocolStubs.PROTOCOL_MAJOR, ProtocolStubs.PROTOCOL_MINOR);
        ack.rejectReason = motivo;
        try {
            FrameCodec.writeFrame(saida, ack.encodeProvisional());
            saida.flush();
        } catch (IOException e) {
            log.println("[host] falha ao enviar HelloAck de recusa: " + e.getMessage());
        }
    }

    /**
     * Laco de leitura apos o handshake. No esqueleto, apenas decodifica o framing, valida o CRC
     * e relata. Com {@code flatc}, aqui entra o despacho por {@code MessageBody}.
     *
     * @param entrada fluxo de entrada
     * @param saida fluxo de saida
     * @throws IOException em erro fatal
     */
    private void runReadLoop(InputStream entrada, OutputStream saida) throws IOException {
        long recebidas = 0;
        long inicioRecebimento = System.currentTimeMillis();
        long ultimoFrameEm = System.currentTimeMillis();
        long ultimoHeartbeat = 0;
        while (true) {
            // Heartbeat do host: enviamos o Envelope provisorio a cada
            // HEARTBEAT_INTERVAL_MS, independentemente de o cliente estar ou nao enviando
            // frames (o receptor Rust decodifica e registra liveness/HeartbeatAck).
            // O peer que nao decodificar o texto apenas ignora o frame e valida o CRC.
            long agoraAntes = System.currentTimeMillis();
            if (agoraAntes - ultimoHeartbeat >= HEARTBEAT_INTERVAL_MS) {
                try {
                    ProtocolStubs.Heartbeat hb = new ProtocolStubs.Heartbeat();
                    hb.uptimeMs = agoraAntes - inicioRecebimento;
                    hb.tickCount = recebidas;
                    hb.pendingRequests = 0;
                    FrameCodec.writeFrame(saida, ProtocolStubs.encodeHeartbeatProvisional(hb));
                    saida.flush();
                    ultimoHeartbeat = agoraAntes;
                } catch (IOException falha) {
                    log.println("[host] falha ao enviar Heartbeat: " + falha.getMessage());
                    return;
                }
            }

            byte[] payload;
            try {
                payload = FrameCodec.readFrameOrNull(entrada);
            } catch (SocketTimeoutException e) {
                // Silencio do cliente: o contrato (bridge_transport.md secao 6) trata
                // HEARTBEAT_TIMEOUT_MS sem nenhum frame como peer morto.
                long agora = System.currentTimeMillis();
                long ociosoMs = agora - ultimoFrameEm;
                if (ociosoMs >= HEARTBEAT_TIMEOUT_MS) {
                    log.printf("[host] cliente inativo por %d ms (limite %d ms); encerrando%n",
                            ociosoMs, HEARTBEAT_TIMEOUT_MS);
                    return;
                }
                continue;
            } catch (IOException e) {
                // Frame malformado -> fatal: o fluxo esta desalinchado.
                log.println("[host] erro fatal de enquadramento: " + e.getMessage());
                return;
            }
            if (payload == null) {
                log.printf("[host] EOF do cliente apos %d frames; encerrando%n", recebidas);
                return;
            }
            recebidas++;
            ultimoFrameEm = System.currentTimeMillis();
            // TODO(flatc): decodificar Envelope FlatBuffers e despachar:
            //   StateChanged / Heartbeat / WorldSnapshot / GameEvent -> evento para o launcher
            //   InputCommand / ChatMessage / Command -> fila do thread do jogo
            // Hoje o payload e opaco para o host (so o CRC foi validado), exceto por um
            // Heartbeat provisorio que o receptor Rust possa enviar (nao e obrigatorio).
            String resumo = describeProvisional(payload);
            log.printf("[host] frame #%d: %d bytes (CRC ok; %s)%n",
                    recebidas, payload.length, resumo);
        }
    }

    /**
     * Resumo de um payload pos-handshake: tenta o Envelope provisorio de texto
     * ({@code E|Heartbeat|...}, etc.); se nao casar, informa que o payload e opaco
     * (FlatBuffers ainda nao decodificado).
     */
    private static String describeProvisional(byte[] payload) {
        try {
            ProtocolStubs.Envelope env = ProtocolStubs.decodeEnvelopeProvisional(payload);
            return env.bodyType().name() + " (provisorio)";
        } catch (IOException | RuntimeException e) {
            return "TODO: decodificar FlatBuffers";
        }
    }

    // ---------------------------------------------------------------------
    // Token
    // ---------------------------------------------------------------------

    /**
     * Gera o token de sessao: 32 bytes de um CSPRNG ({@link SecureRandom}), em hex minusculo
     * de 64 caracteres.
     *
     * <p><b>Nunca</b> usar {@code java.util.Random} ou {@code Math.random()} aqui.
     *
     * @return 64 caracteres hex
     */
    private static String gerarToken() {
        SecureRandom random = new SecureRandom();
        byte[] bytes = new byte[TOKEN_BYTES];
        random.nextBytes(bytes);
        // HexFormat e JDK 17+. Se a versao alvo for menor, trocar por implementacao manual.
        return HexFormat.of().formatHex(bytes);
    }

    // ---------------------------------------------------------------------
    // Utilitarios (package-private para testes)
    // ---------------------------------------------------------------------

    /** Token desta instancia (package-private: so para testes). */
    String tokenParaTeste() {
        return token;
    }

    /** Milissegundos desde a criacao do host (uptime do Heartbeat). */
    long uptimeMs() {
        return System.currentTimeMillis() - inicioMs;
    }

    /**
     * Valida o formato do token (64 caracteres hex). Existe para o autoteste e para o launcher
     * conferir que nao embaralhou a linha READY.
     *
     * @param t token
     * @return {@code true} se casar com {@code [0-9a-f]{64}}
     */
    public static boolean tokenValido(String t) {
        if (t == null || t.length() != ProtocolStubs.SESSION_TOKEN_HEX_LEN) {
            return false;
        }
        for (int i = 0; i < t.length(); i++) {
            char c = t.charAt(i);
            boolean hex = (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f');
            if (!hex) {
                return false;
            }
        }
        return true;
    }

    /**
     * Monta a linha READY. Extraido para poder ser testado/verificado sem socket — o leitor
     * do launcher e o regex de {@code bridge_transport.md} devem aceitar exatamente isto.
     *
     * @param porta porta efemera
     * @param token 64 hex
     * @return a linha completa, <b>sem</b> o newline final
     */
    public static String montarLinhaReady(int porta, String token) {
        if (porta <= 0 || porta > 65535) {
            throw new IllegalArgumentException("porta fora de faixa: " + porta);
        }
        if (!tokenValido(token)) {
            throw new IllegalArgumentException("token invalido (esperado 64 hex minusculo)");
        }
        return READY_PREFIX + "{\"port\":" + porta + ",\"token\":\"" + token + "\"}";
    }

    /**
     * Autoteste sem socket: confere formato do token e da linha READY e a comparacao de token.
     * Roda com {@code java -cp out horizons.bridge.host.HorizonsHost --selftest} ... (nao
     * implementado como flag de argumento; aqui e um metodo para chamar manualmente).
     *
     * @return {@code true} se todos os checks passaram
     */
    static boolean autoteste() {
        boolean ok = true;

        String t = gerarToken();
        boolean tOk = tokenValido(t);
        System.out.println("token gerado 64 hex: " + (tOk ? "[OK]" : "[FALHOU]") + " len=" + t.length());
        ok &= tOk;

        String linha = montarLinhaReady(54321, t);
        String esperado = "HORIZONS-BRIDGE-READY {\"port\":54321,\"token\":\"" + t + "\"}";
        boolean lOk = esperado.equals(linha);
        System.out.println("linha READY: " + (lOk ? "[OK]" : "[FALHOU]"));
        ok &= lOk;

        boolean cmpOk = ProtocolStubs.tokenEquals(t, t)
                && !ProtocolStubs.tokenEquals(t, t.substring(0, 63) + (t.endsWith("a") ? "b" : "a"));
        System.out.println("Comparacao de token: " + (cmpOk ? "[OK]" : "[FALHOU]"));
        ok &= cmpOk;

        // MessageDigest.isEqual exige arrays de mesmo tamanho; garantir que nao lanca.
        boolean curtoOk = !ProtocolStubs.tokenEquals(t, "curto");
        System.out.println("Token de tamanho diferente rejeitado: " + (curtoOk ? "[OK]" : "[FALHOU]"));
        ok &= curtoOk;

        // Hello provisorio ida e volta
        try {
            ProtocolStubs.Hello h = new ProtocolStubs.Hello();
            h.version = new ProtocolStubs.ProtocolVersion(1, 0);
            h.role = "launcher-rust";
            h.sessionToken = t;
            h.minecraftVersion = "1.20.1";
            h.loader = "fabric";
            ProtocolStubs.Hello volta = ProtocolStubs.Hello.decodeProvisional(h.encodeProvisional());
            boolean rtOk = "launcher-rust".equals(volta.role) && t.equals(volta.sessionToken)
                    && "fabric".equals(volta.loader) && "1.20.1".equals(volta.minecraftVersion);
            System.out.println("Hello provisorio ida-e-volta: " + (rtOk ? "[OK]" : "[FALHOU]")
                    + " bytes=" + h.encodeProvisional().length);
            ok &= rtOk;
        } catch (IOException e) {
            System.out.println("Hello provisorio ida-e-volta: [FALHOU] " + e.getMessage());
            ok = false;
        }

        System.out.println(ok ? "AUTOTESTE HOST: OK" : "AUTOTESTE HOST: FALHOU");
        return ok;
    }
}
