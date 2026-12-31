package io.provisa.jdbc;

import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import com.sun.net.httpserver.HttpServer;
import com.sun.net.httpserver.HttpsConfigurator;
import com.sun.net.httpserver.HttpsServer;
import org.apache.arrow.flight.ActionType;
import org.apache.arrow.flight.Criteria;
import org.apache.arrow.flight.FlightDescriptor;
import org.apache.arrow.flight.FlightInfo;
import org.apache.arrow.flight.FlightServer;
import org.apache.arrow.flight.Location;
import org.apache.arrow.flight.NoOpFlightProducer;
import org.apache.arrow.flight.Ticket;
import org.apache.arrow.memory.BufferAllocator;
import org.apache.arrow.memory.RootAllocator;
import org.apache.arrow.vector.IntVector;
import org.apache.arrow.vector.VectorSchemaRoot;
import org.apache.arrow.vector.types.pojo.ArrowType;
import org.apache.arrow.vector.types.pojo.Field;
import org.apache.arrow.vector.types.pojo.Schema;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import javax.net.ssl.KeyManagerFactory;
import javax.net.ssl.SSLContext;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.KeyStore;
import java.sql.Connection;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.sql.Statement;
import java.util.ArrayList;
import java.util.Base64;
import java.util.Collections;
import java.util.List;
import java.util.Properties;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.locks.ReentrantReadWriteLock;

import static org.junit.jupiter.api.Assertions.*;

/**
 * The driver's Arrow Flight connection is encrypted when the server's address is https, the
 * server's certificate is checked, and a failed check is never retried in plaintext (REQ-1228).
 *
 * <p>The Flight servers are real ones on ports the kernel picks, and each keeps every call that
 * reaches it, so what is proven is what reaches them, not the address the driver was told to
 * dial. The driver runs in a JVM of its own, started with the trust store a user would name: a
 * JVM reads its trusted authorities once.
 */
class FlightTlsTest {

    private static final String STORE_PASSWORD = "changeit";
    private static final Schema SCHEMA =
        new Schema(List.of(Field.nullable("n", new ArrowType.Int(32, true))));

    /** A certificate and its key: as a key store for the API stub, as PEM files for Flight. */
    record Identity(KeyStore store, Path certificate, Path key) {}

    @TempDir
    static Path files;
    private static Identity trusted;
    private static Identity misnamed;
    private static Identity untrusted;
    private static Path trustStore;

    @BeforeAll
    static void certificates() throws Exception {
        trusted = identity("trusted", "dns:localhost,ip:127.0.0.1");
        misnamed = identity("misnamed", "dns:elsewhere.test");
        untrusted = identity("untrusted", "dns:localhost,ip:127.0.0.1");
        KeyStore authorities = KeyStore.getInstance("PKCS12");
        authorities.load(null, null);
        authorities.setCertificateEntry("trusted", trusted.store().getCertificate("trusted"));
        authorities.setCertificateEntry("misnamed", misnamed.store().getCertificate("misnamed"));
        trustStore = files.resolve("authorities.p12");
        try (OutputStream out = Files.newOutputStream(trustStore)) {
            authorities.store(out, STORE_PASSWORD.toCharArray());
        }
    }

    /** A self-signed certificate for the names, as an install generates when given none. */
    private static Identity identity(String alias, String names) throws Exception {
        Path store = files.resolve(alias + ".p12");
        Process keytool = new ProcessBuilder(
            Path.of(System.getProperty("java.home"), "bin", "keytool").toString(),
            "-genkeypair", "-alias", alias, "-keyalg", "RSA", "-keysize", "2048", "-validity", "2",
            "-dname", "CN=" + alias, "-ext", "san=" + names, "-storetype", "PKCS12",
            "-keystore", store.toString(), "-storepass", STORE_PASSWORD)
            .redirectErrorStream(true).start();
        String said = new String(keytool.getInputStream().readAllBytes(), StandardCharsets.UTF_8);
        assertEquals(0, keytool.waitFor(), said);
        KeyStore loaded = KeyStore.getInstance("PKCS12");
        try (InputStream in = Files.newInputStream(store)) {
            loaded.load(in, STORE_PASSWORD.toCharArray());
        }
        return new Identity(
            loaded,
            pem(alias + ".crt", "CERTIFICATE", loaded.getCertificate(alias).getEncoded()),
            pem(alias + ".key", "PRIVATE KEY",
                loaded.getKey(alias, STORE_PASSWORD.toCharArray()).getEncoded()));
    }

    private static Path pem(String file, String type, byte[] der) throws IOException {
        String body = Base64.getMimeEncoder(64, new byte[]{'\n'}).encodeToString(der);
        return Files.writeString(files.resolve(file),
            "-----BEGIN " + type + "-----\n" + body + "\n-----END " + type + "-----\n");
    }

    // ── the servers ──

    private final BufferAllocator allocator = new RootAllocator();
    private final ReentrantReadWriteLock streaming = new ReentrantReadWriteLock();
    /** Every call that reached the Flight server: "probe", "listed", or the token of a query. */
    private final List<String> flightCalls = Collections.synchronizedList(new ArrayList<>());
    private final List<String> apiPaths = Collections.synchronizedList(new ArrayList<>());
    private FlightServer flight;
    private HttpServer api;

    /** A Flight server serving TLS as {@code identity}, or plaintext when it is null. */
    private int flight(Identity identity) throws IOException {
        Location any = identity == null
            ? Location.forGrpcInsecure("127.0.0.1", 0) : Location.forGrpcTls("127.0.0.1", 0);
        FlightServer.Builder builder = FlightServer.builder(allocator, any, new NoOpFlightProducer() {
            @Override
            public void listActions(CallContext context, StreamListener<ActionType> listener) {
                flightCalls.add("probe");
                listener.onCompleted();
            }

            @Override
            public void listFlights(CallContext context, Criteria criteria, StreamListener<FlightInfo> listener) {
                flightCalls.add("listed");
                listener.onNext(new FlightInfo(
                    SCHEMA, FlightDescriptor.path("shop", "orders"), List.of(), -1, -1));
                listener.onCompleted();
            }

            @Override
            public void getStream(CallContext context, Ticket ticket, ServerStreamListener listener) {
                JsonObject asked = JsonParser.parseString(
                    new String(ticket.getBytes(), StandardCharsets.UTF_8)).getAsJsonObject();
                flightCalls.add(asked.get("token").getAsString());
                streaming.readLock().lock();
                try (VectorSchemaRoot root = VectorSchemaRoot.create(SCHEMA, allocator)) {
                    listener.start(root);
                    ((IntVector) root.getVector("n")).setSafe(0, 1);
                    root.setRowCount(1);
                    listener.putNext();
                    listener.completed();
                } finally {
                    streaming.readLock().unlock();
                }
            }
        });
        if (identity != null) {
            builder.useTls(identity.certificate().toFile(), identity.key().toFile());
        }
        flight = builder.build();
        flight.start();
        return flight.getPort();
    }

    /** The HTTP API, over https as {@code identity} or over http when it is null; returns its port. */
    private int api(Identity identity) throws Exception {
        InetSocketAddress any = new InetSocketAddress("127.0.0.1", 0);
        if (identity != null) {
            KeyManagerFactory keys = KeyManagerFactory.getInstance(KeyManagerFactory.getDefaultAlgorithm());
            keys.init(identity.store(), STORE_PASSWORD.toCharArray());
            SSLContext context = SSLContext.getInstance("TLS");
            context.init(keys.getKeyManagers(), null, null);
            HttpsServer server = HttpsServer.create(any, 0);
            server.setHttpsConfigurator(new HttpsConfigurator(context));
            api = server;
        } else {
            api = HttpServer.create(any, 0);
        }
        api.createContext("/", exchange -> {
            String path = exchange.getRequestURI().getPath();
            apiPaths.add(path);
            exchange.getRequestBody().readAllBytes();
            String body = switch (path) {
                case "/auth/login" -> "{\"access_token\": \"tok\", \"token_type\": \"bearer\"}";
                case "/data/catalog" -> "{\"tables\": []}";
                default -> "{\"data\": {\"sql\": [{\"n\": 1}]}}";
            };
            byte[] bytes = body.getBytes(StandardCharsets.UTF_8);
            exchange.sendResponseHeaders(200, bytes.length);
            exchange.getResponseBody().write(bytes);
            exchange.close();
        });
        api.start();
        return api.getAddress().getPort();
    }

    @AfterEach
    void stop() throws Exception {
        if (api != null) api.stop(0);
        if (flight != null) flight.close();
        // The stub's allocator closes once no producer call still holds a root from it.
        streaming.writeLock().lock();
        try {
            allocator.close();
        } finally {
            streaming.writeLock().unlock();
        }
    }

    // ── the driver, in a JVM of its own ──

    /** Connects, runs one query and lists the tables; prints what it read, or the refusal. */
    static final class Reader {
        public static void main(String[] args) throws Exception {
            Properties props = new Properties();
            props.setProperty("user", "alice");
            props.setProperty("password", "secret");
            Class.forName("io.provisa.jdbc.ProvisaDriver");
            try (Connection conn = new ProvisaDriver().connect(args[0], props)) {
                if (conn == null) {
                    System.out.println("RESULT not an address this driver takes");
                    return;
                }
                StringBuilder read = new StringBuilder("RESULT ");
                try (Statement stmt = conn.createStatement();
                     ResultSet rows = stmt.executeQuery("SELECT 1 AS n")) {
                    while (rows.next()) read.append("n=").append(rows.getInt("n")).append(' ');
                    read.append("over ").append(rows instanceof FlightStreamResultSet ? "flight" : "http");
                }
                try (ResultSet tables = conn.getMetaData().getTables(null, null, "%", null)) {
                    while (tables.next()) read.append(" table=").append(tables.getString("TABLE_NAME"));
                }
                System.out.println(read);
            } catch (SQLException refused) {
                System.out.println("RESULT refused: " + refused.getMessage());
            }
            System.exit(0);
        }
    }

    private static String read(String url) throws Exception {
        Path output = Files.createTempFile(files, "reader", ".log");
        Process reader = new ProcessBuilder(
            Path.of(System.getProperty("java.home"), "bin", "java").toString(),
            "-Djavax.net.ssl.trustStore=" + trustStore,
            "-Djavax.net.ssl.trustStorePassword=" + STORE_PASSWORD,
            "-cp", System.getProperty("java.class.path"), Reader.class.getName(), url)
            .redirectErrorStream(true).redirectOutput(output.toFile()).start();
        boolean ended = reader.waitFor(60, TimeUnit.SECONDS);
        if (!ended) reader.destroyForcibly();
        String said = Files.readString(output);
        assertTrue(ended, "the driver did not finish: " + said);
        return said.lines().filter(line -> line.startsWith("RESULT ")).findFirst()
            .orElseGet(() -> fail("the driver printed no result: " + said))
            .substring("RESULT ".length());
    }

    private static int closedPort() throws IOException {
        try (ServerSocket socket = new ServerSocket(0)) {
            return socket.getLocalPort();
        }
    }

    private static String https(int apiPort, int flightPort) {
        return "jdbc:provisa:https://127.0.0.1:" + apiPort + "?flight_port=" + flightPort;
    }

    private static String http(int apiPort, int flightPort) {
        return "jdbc:provisa://127.0.0.1:" + apiPort + "?flight_port=" + flightPort;
    }

    private void nothingReachedFlightAndNothingFollowedTheSignIn() {
        assertEquals(List.of(), flightCalls, "nothing, the token included, reaches the Flight server");
        assertEquals(List.of("/auth/login"), apiPaths, "a refused Flight port is not worked around");
    }

    // ── an https address ──

    @Test
    void anHttpsAddressReadsOverTlsFromAServerWhoseAuthorityIsTrusted() throws Exception {
        String read = read(https(api(trusted), flight(trusted)));
        assertEquals("n=1 over flight table=orders", read);
        assertEquals(List.of("probe", "tok", "listed"), flightCalls);
        assertEquals(List.of("/auth/login"), apiPaths);
    }

    @Test
    void anUntrustedCertificateIsRefusedBeforeTheTokenIsSent() throws Exception {
        String read = read(https(api(trusted), flight(untrusted)));
        assertTrue(read.startsWith("refused: ") && read.contains("unable to find valid certification path"), read);
        nothingReachedFlightAndNothingFollowedTheSignIn();
    }

    @Test
    void aTrustedCertificateForAnotherHostIsRefused() throws Exception {
        String read = read(https(api(trusted), flight(misnamed)));
        assertTrue(read.startsWith("refused: ") && read.contains("127.0.0.1"), read);
        nothingReachedFlightAndNothingFollowedTheSignIn();
    }

    @Test
    void anHttpsAddressNeverReturnsToAPlaintextFlightPort() throws Exception {
        String read = read(https(api(trusted), flight(null)));
        assertTrue(read.startsWith("refused: ") && read.contains("flight_tls"), read);
        nothingReachedFlightAndNothingFollowedTheSignIn();
    }

    @Test
    void anUnreachableFlightPortBehindAnHttpsAddressReadsOverHttps() throws Exception {
        assertEquals("n=1 over http", read(https(api(trusted), closedPort())));
        assertEquals(List.of("/auth/login", "/data/sql", "/data/catalog"), apiPaths);
    }

    @Test
    void anHttpsApiWithAnUntrustedCertificateIsNotSignedInTo() throws Exception {
        String read = read(https(api(untrusted), closedPort()));
        assertTrue(read.startsWith("refused: Sign-in failed")
            && read.contains("unable to find valid certification path"), read);
        assertEquals(List.of(), apiPaths);
    }

    // ── flight_tls ──

    @Test
    void flightTlsFalseReadsAPlaintextFlightPortBehindAnHttpsAddress() throws Exception {
        String read = read(https(api(trusted), flight(null)) + "&flight_tls=false");
        assertEquals("n=1 over flight table=orders", read);
        assertEquals(List.of("probe", "tok", "listed"), flightCalls);
    }

    @Test
    void flightTlsTrueNeverSendsTheTokenToAPlaintextFlightPort() throws Exception {
        String read = read(http(api(null), flight(null)) + "&flight_tls=true");
        assertTrue(read.startsWith("refused: "), read);
        nothingReachedFlightAndNothingFollowedTheSignIn();
    }

    @Test
    void flightTlsTrueReadsATlsFlightPortBesideAnHttpAddress() throws Exception {
        String read = read(http(api(null), flight(trusted)) + "&flight_tls=true");
        assertEquals("n=1 over flight table=orders", read);
    }

    @Test
    void anHttpAddressReadsInPlaintext() throws Exception {
        assertEquals("n=1 over flight table=orders", read(http(api(null), flight(null))));
    }

    @Test
    void flightTlsIsTrueOrFalseAndNothingElse() {
        Properties props = new Properties();
        props.setProperty("flight_tls", "yes");
        SQLException refused = assertThrows(SQLException.class,
            () -> new ProvisaDriver().connect("jdbc:provisa://127.0.0.1:1", props));
        assertEquals("flight_tls must be true or false, got: yes", refused.getMessage());
    }
}
