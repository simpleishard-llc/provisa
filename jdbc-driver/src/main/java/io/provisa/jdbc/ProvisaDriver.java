package io.provisa.jdbc;

import java.sql.*;
import java.util.Properties;
import java.util.logging.Logger;

/**
 * Provisa JDBC Driver.
 *
 * Connection URL format: jdbc:provisa://host:port[?role=...&flight_port=...&flight_tls=...], or
 * jdbc:provisa:https://host[:port][?...] for a server whose address is https (REQ-1228).
 * Properties: user, password, role, flight_port, flight_tls
 */
public class ProvisaDriver implements Driver {

    private static final String HTTP_PREFIX = "jdbc:provisa://";
    private static final String HTTPS_PREFIX = "jdbc:provisa:https://";

    static {
        try {
            DriverManager.registerDriver(new ProvisaDriver());
        } catch (SQLException e) {
            throw new RuntimeException("Failed to register Provisa JDBC driver", e);
        }
    }

    @Override
    public Connection connect(String url, Properties info) throws SQLException {
        if (!acceptsURL(url)) return null;

        boolean https = url.startsWith(HTTPS_PREFIX);
        String remainder = url.substring((https ? HTTPS_PREFIX : HTTP_PREFIX).length());

        // Split off query string: host:port?role=...
        String hostPort = remainder;
        // REQ-690/REQ-694: client-side decryption params (connection URL or Properties).
        String kmsProvider = info.getProperty("kms_provider");
        String kmsKeyArn = info.getProperty("kms_key_arn");
        String kmsMasterKey = info.getProperty("kms_master_key"); // base64, local provider only
        // The role to act as: one role the user holds, or a comma-separated set of them.
        String role = info.getProperty("role");
        // The Arrow Flight port, when it is not the conventional one beside the HTTP port.
        String flightPort = info.getProperty("flight_port");
        // Whether the Flight port is dialled over TLS, when that is not what the address says.
        String flightTls = info.getProperty("flight_tls");
        int qIdx = remainder.indexOf('?');
        if (qIdx >= 0) {
            hostPort = remainder.substring(0, qIdx);
            String query = remainder.substring(qIdx + 1);
            for (String param : query.split("&")) {
                String[] kv = param.split("=", 2);
                if (kv.length != 2) continue;
                switch (kv[0]) {
                    case "flight_port": flightPort = kv[1]; break;
                    case "flight_tls": flightTls = kv[1]; break;
                    case "role": role = java.net.URLDecoder.decode(kv[1], java.nio.charset.StandardCharsets.UTF_8); break;
                    case "kms_provider": kmsProvider = kv[1]; break;
                    case "kms_key_arn": kmsKeyArn = kv[1]; break;
                    case "kms_master_key": kmsMasterKey = kv[1]; break;
                    default: break;
                }
            }
        }

        // Strip trailing path segments
        int slashIdx = hostPort.indexOf('/');
        if (slashIdx >= 0) hostPort = hostPort.substring(0, slashIdx);

        String baseUrl = (https ? "https://" : "http://") + hostPort;
        String user = info.getProperty("user", "");
        String password = info.getProperty("password", "");

        ProvisaConnection conn = new ProvisaConnection(
            baseUrl, user, password, role, parseFlightPort(flightPort), parseFlightTls(flightTls));
        conn.configureEncryption(kmsProvider, kmsKeyArn, kmsMasterKey);
        return conn;
    }

    private static Integer parseFlightPort(String flightPort) throws SQLException {
        if (flightPort == null || flightPort.isEmpty()) return null;
        try {
            return Integer.valueOf(flightPort);
        } catch (NumberFormatException e) {
            throw new SQLException("flight_port must be a port number, got: " + flightPort, e);
        }
    }

    private static Boolean parseFlightTls(String flightTls) throws SQLException {
        if (flightTls == null || flightTls.isEmpty()) return null;
        return switch (flightTls) {
            case "true" -> Boolean.TRUE;
            case "false" -> Boolean.FALSE;
            default -> throw new SQLException("flight_tls must be true or false, got: " + flightTls);
        };
    }

    @Override
    public boolean acceptsURL(String url) {
        return url != null && (url.startsWith(HTTP_PREFIX) || url.startsWith(HTTPS_PREFIX));
    }

    @Override
    public DriverPropertyInfo[] getPropertyInfo(String url, Properties info) {
        DriverPropertyInfo roleProp = new DriverPropertyInfo("role", info.getProperty("role"));
        roleProp.description = "The role to act as: one role the user holds, or a comma-separated "
            + "set of them. Omitted: the server derives the role from the signed-in identity.";
        DriverPropertyInfo flightPortProp =
            new DriverPropertyInfo("flight_port", info.getProperty("flight_port"));
        flightPortProp.description = "The Arrow Flight port, when it is not the conventional one "
            + "beside the HTTP port (8815 beside 8001). Queries run over Flight when it answers.";
        DriverPropertyInfo flightTlsProp =
            new DriverPropertyInfo("flight_tls", info.getProperty("flight_tls"));
        flightTlsProp.description = "Whether Arrow Flight is dialled over TLS: true or false. "
            + "Omitted: TLS when the server's address is https.";
        flightTlsProp.choices = new String[]{"true", "false"};
        return new DriverPropertyInfo[]{
            new DriverPropertyInfo("user", info.getProperty("user")),
            new DriverPropertyInfo("password", info.getProperty("password")),
            roleProp,
            flightPortProp,
            flightTlsProp,
        };
    }

    @Override public int getMajorVersion() { return 0; }
    @Override public int getMinorVersion() { return 2; }
    @Override public boolean jdbcCompliant() { return false; }
    @Override public Logger getParentLogger() { return Logger.getLogger("io.provisa.jdbc"); }
}
