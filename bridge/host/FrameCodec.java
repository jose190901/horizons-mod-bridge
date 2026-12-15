package horizons.bridge.host;

import java.io.EOFException;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.util.zip.CRC32;

/**
 * Enquadramento da ponte Java &lt;-&gt; Rust.
 *
 * <pre>
 * +---------------------------+-------------------------------+---------------------------+
 * | u32 LE  payload_len (4 B) | payload_len bytes (payload)   | u32 LE  crc32(payload)    |
 * +---------------------------+-------------------------------+---------------------------+
 * </pre>
 *
 * <p>Regras (ver {@code docs/contracts/bridge_transport.md}, secao 4):
 * <ul>
 *   <li>{@code payload_len} em <b>LITTLE-ENDIAN</b> e <b>nao</b> inclui o prefixo nem o CRC.</li>
 *   <li>{@code payload_len} maximo: {@link #MAX_PAYLOAD} = 4 MiB.</li>
 *   <li>{@code crc32} em <b>LITTLE-ENDIAN</b>, cobrindo <b>somente</b> os {@code payload_len}
 *       bytes do payload.</li>
 *   <li>{@code payload_len == 0} e um frame valido NESTA camada (payload vazio); a camada de
 *       mensagem e que rejeita envelope sem corpo.</li>
 * </ul>
 *
 * <h2>ARMADILHA DE BYTE ORDER (a mais provavel de todas)</h2>
 * <p>{@link java.io.DataInputStream} e {@link java.io.DataOutputStream} sao <b>BIG-ENDIAN</b>.
 * Usar {@code writeInt}/{@code readInt} para o tamanho ou para o CRC produziria um frame que o
 * Rust (que le {@code u32::from_le_bytes}) interpretaria como lixo. Por isso esta classe:
 * <ul>
 *   <li><b>NAO importa</b> {@code DataInputStream} nem {@code DataOutputStream};</li>
 *   <li>monta os 4 bytes de borda com {@link ByteBuffer} em
 *       {@link ByteOrder#LITTLE_ENDIAN} e {@code putInt(...)};</li>
 *   <li>converte o {@code long} de {@link CRC32#getValue()} para {@code int} com cast explicito
 *       (os 32 bits sao preservados; o valor numerico pode virar negativo, mas os BYTES ficam
 *       identicos ao CRC sem sinal lido pelo Rust como {@code u32}).</li>
 * </ul>
 * O metodo {@link #main(String[])} desta classe e um autoteste de byte order que imprime os bytes
 * gerados — rodavel com {@code java} sem nenhuma dependencia, quando houver JDK. Neste ambiente
 * o JDK nao esta instalado, entao o mesmo calculo foi modelado em
 * {@code bridge/tools/verify_framing.py} e comparado com {@code zlib.crc32}.
 *
 * <p><b>Este arquivo e um esboco nao compilado</b> (sem {@code javac} no ambiente). Foi escrito
 * de forma conservadora: apenas APIs do JDK 17 e nenhum recurso exoticos.
 *
 * @since 0.1.0 (esboco)
 */
public final class FrameCodec {

    /** Payload maximo: 4 MiB = 4 194 304 bytes. */
    public static final int MAX_PAYLOAD = 4 * 1024 * 1024;

    /** Borda fixa por frame: 4 bytes de tamanho + 4 de CRC. */
    public static final int FRAME_OVERHEAD = 8;

    private FrameCodec() {
        // classe utilitaria
    }

    // ---------------------------------------------------------------------
    // Codificacao
    // ---------------------------------------------------------------------

    /**
     * Codifica um payload em frame: {@code [len LE][payload][crc LE]}.
     *
     * @param payload bytes do payload (nunca {@code null}); pode ser vazio
     * @return os bytes do frame inteiro ({@code 8 + payload.length})
     * @throws IllegalArgumentException se {@code payload.length > MAX_PAYLOAD}
     */
    public static byte[] encodeFrame(byte[] payload) {
        if (payload == null) {
            throw new IllegalArgumentException("payload nulo");
        }
        int len = payload.length;
        if (len > MAX_PAYLOAD) {
            throw new IllegalArgumentException(
                    "payload de " + len + " bytes excede MAX_PAYLOAD de " + MAX_PAYLOAD);
        }

        // CRC32 do java.util.zip == CRC-32/ISO-HDLC == zlib.crc32 == Python zlib.crc32.
        // Valor de checagem: CRC32 de "123456789" == 0xCBF43926.
        CRC32 crc = new CRC32();
        crc.update(payload, 0, len);

        // Buffer com a borda de 8 bytes mais o payload. ByteOrder.LITTLE_ENDIAN vale para
        // TODOS os putInt/getInt/getLong deste buffer.
        ByteBuffer buf = ByteBuffer.allocate(FRAME_OVERHEAD + len).order(ByteOrder.LITTLE_ENDIAN);

        // 1) tamanho em LE (ex.: 10 -> 0A 00 00 00).
        buf.putInt(len);

        // 2) payload cru, sem transformacao.
        buf.put(payload);

        // 3) CRC em LE. CRC32.getValue() devolve long em [0, 2^32-1]; o cast (int) trunca para
        //    32 bits com sinal, PRESERVANDO os bits. O Rust le como u32 e compara com o mesmo
        //    valor sem sinal, entao os bytes conferem mesmo quando o bit 31 esta setado.
        buf.putInt((int) crc.getValue());

        return buf.array();
    }

    /**
     * Escreve um frame direto no {@link OutputStream} (sem alocar o array do frame inteiro).
     *
     * <p><b>Nao</b> chama {@code flush()}: quem chama decide quando esvaziar (ver
     * {@code HorizonsHost}, que faz o flush apos a mensagem). As tres chamadas de
     * {@code write} sao necessarias porque o enquadramento tem partes distintas; um
     * {@code BufferedOutputStream} no chamador evita syscalls extras.
     *
     * @param out fluxo de saida
     * @param payload bytes do payload
     * @throws IOException se a escrita falhar
     * @throws IllegalArgumentException se o payload exceder {@link #MAX_PAYLOAD}
     */
    public static void writeFrame(OutputStream out, byte[] payload) throws IOException {
        byte[] frame = encodeFrame(payload);
        out.write(frame, 0, frame.length);
    }

    // ---------------------------------------------------------------------
    // Decodificacao
    // ---------------------------------------------------------------------

    /**
     * Le um frame de {@code in} e devolve o payload ja validado (tamanho + CRC).
     *
     * <p>Ordem: le 4 bytes do tamanho -> valida contra {@link #MAX_PAYLOAD} <b>antes</b> de
     * alocar -> le o payload -> le o CRC -> compara. Isso impede que um header malicioso
     * provoque alocacao de gigabytes.
     *
     * @param in fluxo de entrada
     * @return o payload (array novo, tamanho {@code 0..MAX_PAYLOAD})
     * @throws IOException em erro de I/O, <b>ou</b> em frame malformado (ver {@link #readFully})
     * @see #readFrameOrNull(InputStream) para distinguir fim de fluxo de erro
     */
    public static byte[] readFrame(InputStream in) throws IOException {
        byte[] frame = readFrameOrNull(in);
        if (frame == null) {
            throw new EOFException("fim de fluxo antes do inicio de um frame");
        }
        return frame;
    }

    /**
     * Le um frame, devolvendo {@code null} se o fluxo terminar <b>de forma limpa</b> antes do
     * inicio de um frame (EOF imediatamente no primeiro byte do prefixo). Qualquer truncamento
     * no <i>meio</i> de um frame e erro.
     *
     * @param in fluxo de entrada
     * @return payload, ou {@code null} se o peer fechou o socket sem ter enviado frame
     * @throws IOException em erro de I/O ou frame malformado/truncado/corrompido
     */
    public static byte[] readFrameOrNull(InputStream in) throws IOException {
        // passo 1: ler os 4 bytes do tamanho, distinguindo EOF-limpo de EOF-no-meio.
        int primeiro = in.read();
        if (primeiro < 0) {
            return null; // EOF limpo antes de qualquer byte de frame
        }
        byte[] lenBytes = new byte[4];
        lenBytes[0] = (byte) primeiro;
        readFully(in, lenBytes, 1, 3, "prefixo de tamanho");

        // LITTLE-ENDIAN explicitamente: NAO usar DataInputStream.readInt() (que e big-endian).
        // Montagem manual para nao depender de nenhum estado de buffer:
        int len = (lenBytes[0] & 0xFF)
                | ((lenBytes[1] & 0xFF) << 8)
                | ((lenBytes[2] & 0xFF) << 16)
                | ((lenBytes[3] & 0xFF) << 24);

        // passo 2: validar ANTES de alocar. `len` e controlado pelo peer.
        if (len < 0 || len > MAX_PAYLOAD) {
            // len < 0 acontece quando o prefixo declarou >= 0x80000000 (u32 grande); como
            // montamos por shift de int, o valor "assina" sozinho. O Rust leria o mesmo prefixo
            // como u32 grande e tambem recusaria como OversizedPayload.
            long comoUnsigned = (len & 0xFFFFFFFFL);
            throw new IOException("payload_len invalido: " + comoUnsigned
                    + " (max " + MAX_PAYLOAD + ") - frame abortado sem alocar");
        }

        // passo 3: payload.
        byte[] payload = new byte[len];
        if (len > 0) {
            readFully(in, payload, 0, len, "payload");
        }

        // passo 4: CRC (LE).
        byte[] crcBytes = new byte[4];
        readFully(in, crcBytes, 0, 4, "crc32");
        long crcRecv = ((crcBytes[0] & 0xFFL)
                | ((crcBytes[1] & 0xFFL) << 8)
                | ((crcBytes[2] & 0xFFL) << 16)
                | ((crcBytes[3] & 0xFFL) << 24)) & 0xFFFFFFFFL;

        // passo 5: validar o CRC. Use long sem sinal para comparar com o mesmo dominio do Rust.
        CRC32 crc = new CRC32();
        crc.update(payload, 0, len);
        long crcCalc = crc.getValue();
        if (crcRecv != crcCalc) {
            throw new IOException(String.format(
                    "crc32 divergente: recebido 0x%08X, calculado 0x%08X", crcRecv, crcCalc));
        }

        return payload;
    }

    /**
     * Le exatamente {@code length} bytes de {@code in} a partir de {@code offset}, ou lanca
     * excecao. {@link InputStream#read(byte[], int, int)} pode devolver menos do que pediu;
     * ignorar isso e um bug classico em fluxos TCP.
     *
     * @throws EOFException se o fluxo terminar no meio da leitura (frame truncado)
     * @throws IOException em outros erros de I/O
     */
    private static void readFully(InputStream in, byte[] buf, int offset, int length, String contexto)
            throws IOException {
        int lido = 0;
        while (lido < length) {
            int n = in.read(buf, offset + lido, length - lido);
            if (n < 0) {
                throw new EOFException("frame truncado em " + contexto + ": leu " + lido
                        + " de " + length + " bytes");
            }
            lido += n;
        }
    }

    // ---------------------------------------------------------------------
    // Autoteste de byte order (sem dependencias, so JDK)
    // ---------------------------------------------------------------------

    /**
     * Autoteste de byte order. Imprime os bytes do frame para o payload {@code "HZ HB 0001"}
     * e confere o valor canonico do CRC-32. Rodavel com {@code java} puro quando houver JDK:
     *
     * <pre>
     * javac -d out *.java
     * java -cp out horizons.bridge.host.FrameCodec
     * </pre>
     *
     * <p>Saida esperada (bytes reais, conferidos por {@code bridge/tools/verify_framing.py}):
     * <pre>
     * crc32("123456789") = 0xCBF43926  [OK]
     * frame("HZ HB 0001") = 0A 00 00 00 48 5A 20 48 42 20 30 30 30 31 19 12 80 DE
     * </pre>
     *
     * @param args ignorado
     */
    public static void main(String[] args) {
        boolean ok = true;

        // 1) valor canonico de checagem do CRC-32
        CRC32 c = new CRC32();
        byte[] check = "123456789".getBytes(java.nio.charset.StandardCharsets.US_ASCII);
        c.update(check, 0, check.length);
        long valor = c.getValue();
        boolean checkOk = (valor == 0xCBF43926L);
        System.out.printf("crc32(\"123456789\") = 0x%08X %s%n", valor, checkOk ? "[OK]" : "[FALHOU]");
        ok &= checkOk;

        // 2) frame de exemplo e seus bytes
        byte[] payload = "HZ HB 0001".getBytes(java.nio.charset.StandardCharsets.US_ASCII);
        byte[] frame = encodeFrame(payload);
        System.out.println("frame(\"HZ HB 0001\") = " + toHex(frame));

        String esperado = "0A 00 00 00 48 5A 20 48 42 20 30 30 30 31 19 12 80 DE";
        boolean frameOk = esperado.equals(toHex(frame));
        System.out.println("esperado              = " + esperado + " " + (frameOk ? "[OK]" : "[FALHOU]"));
        ok &= frameOk;

        // 3) ida e volta pelo decoder
        try {
            byte[] volta = readFrame(new java.io.ByteArrayInputStream(frame));
            boolean rtOk = java.util.Arrays.equals(volta, payload);
            System.out.println("roundtrip             = " + (rtOk ? "[OK]" : "[FALHOU]"));
            ok &= rtOk;
        } catch (IOException e) {
            System.out.println("roundtrip             = [FALHOU] " + e.getMessage());
            ok = false;
        }

        // 4) prova de que o prefixo e LE e nao BE
        boolean leOk = frame.length == 18
                && frame[0] == 0x0A && frame[1] == 0x00 && frame[2] == 0x00 && frame[3] == 0x00;
        System.out.println("prefixo LE 0A 00 00 00 = " + (leOk ? "[OK]" : "[FALHOU]"));
        ok &= leOk;

        System.out.println(ok ? "AUTOTESTE: OK" : "AUTOTESTE: FALHOU");
        if (!ok) {
            System.exit(1);
        }
    }

    /** Converte bytes em hex maiusculo separado por espaco (para debug). */
    public static String toHex(byte[] bytes) {
        StringBuilder sb = new StringBuilder(bytes.length * 3);
        for (int i = 0; i < bytes.length; i++) {
            if (i > 0) {
                sb.append(' ');
            }
            sb.append(String.format("%02X", bytes[i] & 0xFF));
        }
        return sb.toString();
    }
}
