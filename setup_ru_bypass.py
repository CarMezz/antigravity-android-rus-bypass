#!/usr/bin/env python3
"""
setup_ru_bypass.py - Integrates RU account & VPN/SmartDNS bypass
(ported from antigravity-bypass-russia v3.1.0) into Yhoanes/antigravity-android.

Commands (run from repository root):
  python3 setup_ru_bypass.py                   # Integrate proxy + ru_auth patch group
  python3 setup_ru_bypass.py --default-bypass  # Also make plain `bash build.sh` include --region-bypass
  python3 setup_ru_bypass.py --check           # Verify integration & dry-run core patches
  python3 setup_ru_bypass.py --rollback        # Cleanly restore original repo files
"""

import argparse
import os
import re
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
BACKUP_DIR = os.path.join(ROOT, ".ru-bypass-backups")
MARKER = "AGY_RU_BYPASS"

# =============================================================================
# 1. SmartDnsConnectProxy.java (Java 8 / Android API 24+, zero external deps)
# =============================================================================
JAVA_PROXY_SRC = r'''package __PACKAGE__;

import android.content.Context;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.os.Build;
import java.io.BufferedInputStream;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.NetworkInterface;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;
import java.util.AbstractMap;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.Date;
import java.util.Enumeration;
import java.util.HashSet;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.Callable;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Future;
import java.util.concurrent.SynchronousQueue;
import java.util.concurrent.ThreadFactory;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;
import javax.net.ssl.SNIHostName;
import javax.net.ssl.SSLParameters;
import javax.net.ssl.SSLSocket;
import javax.net.ssl.SSLSocketFactory;
import org.json.JSONArray;
import org.json.JSONObject;

/**
 * Rootless, zero-dependency, VPN-aware SmartDNS HTTP CONNECT proxy for
 * Antigravity Android (ported from antigravity-bypass-russia v3.1.0).
 */
public final class SmartDnsConnectProxy {

    private static final int PREFERRED_PORT = 18880;
    private static final int DOH_TIMEOUT_MS = 2500;
    private static final int PROBE_TIMEOUT_MS = 3000;
    private static final int PREFLIGHT_TIMEOUT_MS = 2200;
    private static final int CONNECT_TIMEOUT_MS = 10000;
    private static final int HEADER_TIMEOUT_MS = 15000;
    private static final int MAX_DOH_BODY = 65536;
    private static final long CACHE_FRESH_MS = 3 * 60 * 1000L;
    private static final long CACHE_STALE_MS = 10 * 60 * 1000L;
    private static final long VPN_CACHE_MS = 2000L;
    private static final long MAX_LOG_BYTES = 256 * 1024L;
    private static final String DAILY_URL = "https://daily-cloudcode-pa.googleapis.com";

    private static final AtomicInteger DNS_TX = new AtomicInteger(0x1337);

    private static final class DohProvider {
        final String name, host, path;
        final String[] bootstrapIps;
        DohProvider(String name, String host, String path, String... bootstrapIps) {
            this.name = name; this.host = host; this.path = path; this.bootstrapIps = bootstrapIps;
        }
    }

    private static final List<DohProvider> DEFAULT_PROVIDERS = Arrays.asList(
            new DohProvider("dns-ai.ru", "dns.dns-ai.ru", "/dns-query", "45.151.102.219", "194.87.196.13"),
            new DohProvider("eu.geohide.ru", "eu.geohide.ru", "/dns-query", "217.60.245.219", "217.60.245.233")
    );

    private static final Set<String> DEFAULT_AI_SUFFIXES = new HashSet<>(Arrays.asList(
            "antigravity-pa.googleapis.com", "antigravity.googleapis.com",
            "antigravity.google", "antigravity-unleash.goog",
            "cloudcode-pa.googleapis.com", "daily-cloudcode-pa.googleapis.com",
            "daily-cloudcode-pa.sandbox.googleapis.com",
            "cloudaicompanion.googleapis.com", "cloudaicompanion.sandbox.googleapis.com",
            "aicode.googleapis.com", "aida.googleapis.com",
            "generativelanguage.googleapis.com", "aisandbox-pa.googleapis.com",
            "aiplatform.googleapis.com", "s-aiplatform.googleapis.com",
            "optimizationguide-pa.googleapis.com", "developerprofiles-pa.googleapis.com",
            "geller-pa.googleapis.com", "proactivebackend-pa.googleapis.com",
            "robinfrontend-pa.googleapis.com", "gemini.google.com", "aistudio.google.com"
    ));

    // Direct Google Front End CIDRs (v3.1.0) + non-routable / sinkhole ranges
    private static final int[][] EXCLUDED_CIDRS = {
            cidr(142, 250, 0, 0, 15), cidr(172, 217, 0, 0, 16), cidr(172, 253, 0, 0, 16),
            cidr(108, 177, 0, 0, 17), cidr(209, 85, 128, 0, 17), cidr(192, 178, 0, 0, 15),
            cidr(216, 58, 192, 0, 19), cidr(64, 233, 160, 0, 19), cidr(74, 125, 0, 0, 16),
            cidr(216, 239, 32, 0, 19), cidr(0, 0, 0, 0, 8), cidr(10, 0, 0, 0, 8),
            cidr(100, 64, 0, 0, 10), cidr(127, 0, 0, 0, 8), cidr(169, 254, 0, 0, 16),
            cidr(172, 16, 0, 0, 12), cidr(192, 168, 0, 0, 16)
    };

    private static final class CachedRoute {
        final String ip;
        final long freshUntil, staleUntil;
        CachedRoute(String ip, long now) {
            this.ip = ip; this.freshUntil = now + CACHE_FRESH_MS; this.staleUntil = now + CACHE_STALE_MS;
        }
    }

    private static final class Config {
        final String mode;
        final boolean forceDaily, debugLog;
        final List<DohProvider> providers;
        final Set<String> aiSuffixes;
        Config(String mode, boolean forceDaily, boolean debugLog,
               List<DohProvider> providers, Set<String> aiSuffixes) {
            this.mode = mode; this.forceDaily = forceDaily; this.debugLog = debugLog;
            this.providers = providers; this.aiSuffixes = aiSuffixes;
        }
    }

    private static final Object SINGLETON_LOCK = new Object();
    private static volatile SmartDnsConnectProxy SHARED;

    private volatile Context appContext;
    private volatile File filesDir;
    private volatile Config config = new Config("auto", false, true, DEFAULT_PROVIDERS, DEFAULT_AI_SUFFIXES);
    private volatile long configMtime = -1L, configCheckedAt = 0L;

    private final Map<String, CachedRoute> routeCache = new ConcurrentHashMap<>();
    private final Map<String, Object> hostLocks = new ConcurrentHashMap<>();
    private final Set<String> refreshing = Collections.newSetFromMap(new ConcurrentHashMap<String, Boolean>());
    private final Object logLock = new Object();

    private volatile boolean cachedVpn = false;
    private volatile long vpnCheckedAt = 0L;
    private ConnectivityManager.NetworkCallback netCallback;

    // Separate leaf pools -> zero deadlock risk, threads release after 30s idle
    private final ExecutorService dnsPool = new ThreadPoolExecutor(
            0, 8, 30L, TimeUnit.SECONDS, new SynchronousQueue<Runnable>(),
            daemonFactory("AgyBypass-DNS"), new ThreadPoolExecutor.CallerRunsPolicy());
    private final ExecutorService probePool = new ThreadPoolExecutor(
            0, 16, 30L, TimeUnit.SECONDS, new SynchronousQueue<Runnable>(),
            daemonFactory("AgyBypass-Probe"), new ThreadPoolExecutor.CallerRunsPolicy());
    private final ExecutorService ioPool = new ThreadPoolExecutor(
            1, 64, 30L, TimeUnit.SECONDS, new SynchronousQueue<Runnable>(),
            daemonFactory("AgyBypass-IO"), new ThreadPoolExecutor.CallerRunsPolicy());

    private volatile ServerSocket serverSocket;
    private volatile boolean running;
    private volatile int listenPort = -1;

    // -------------------------------------------------------------------------
    // Public entry points for CoreServerService & CoreEnvironment
    // -------------------------------------------------------------------------

    public static int ensureStarted(Context ctx, File filesDir) {
        synchronized (SINGLETON_LOCK) {
            if (SHARED == null) SHARED = new SmartDnsConnectProxy();
            if (ctx != null && SHARED.appContext == null) {
                SHARED.appContext = ctx.getApplicationContext();
                SHARED.registerNetworkWatcher();
            }
            if (filesDir != null && SHARED.filesDir == null) {
                SHARED.filesDir = filesDir;
                SHARED.ensureDefaultConfig();
                SHARED.reloadConfig(true);
            }
            if (!SHARED.running) {
                try {
                    SHARED.startInternal(PREFERRED_PORT);
                } catch (IOException e) {
                    SHARED.log("Start error: " + e.getMessage());
                    return -1;
                }
            }
            return SHARED.listenPort;
        }
    }

    public static void stopShared() {
        synchronized (SINGLETON_LOCK) {
            if (SHARED != null) {
                SHARED.stopInternal();
                SHARED = null;
            }
        }
    }

    public static void applyToEnv(Map<String, String> env) {
        if (env == null) return;
        String home = env.get("HOME");
        int port = ensureStarted(null, (home != null && !home.isEmpty()) ? new File(home) : null);
        if (port <= 0) return;

        SmartDnsConnectProxy inst = SHARED;
        if (inst == null) return;
        inst.reloadConfig(false);
        Config cfg = inst.config;

        String url = "http://127.0.0.1:" + port;
        env.put("HTTPS_PROXY", url);
        env.put("https_proxy", url);
        env.put("AGY_RU_BYPASS_PROXY", url);
        env.put("NO_PROXY", "localhost,127.0.0.1,::1");
        env.put("no_proxy", "localhost,127.0.0.1,::1");

        if (cfg.forceDaily) {
            env.put("CLOUD_CODE_URL", DAILY_URL);
        } else if (!env.containsKey("CLOUD_CODE_URL") && !"direct".equals(cfg.mode)) {
            if (inst.shouldFallbackToDaily()) {
                env.put("CLOUD_CODE_URL", DAILY_URL);
                inst.log("Primary cloudcode-pa failed preflight -> CLOUD_CODE_URL=" + DAILY_URL);
            }
        }
    }

    // -------------------------------------------------------------------------
    // Lifecycle & VPN / Network monitoring
    // -------------------------------------------------------------------------

    private synchronized void startInternal(int preferredPort) throws IOException {
        if (running) return;
        InetAddress lo = InetAddress.getByName("127.0.0.1");
        ServerSocket ss;
        try {
            ss = new ServerSocket(preferredPort, 64, lo);
        } catch (IOException e) {
            ss = new ServerSocket(0, 64, lo);
        }
        serverSocket = ss;
        listenPort = ss.getLocalPort();
        running = true;
        log("Listening on 127.0.0.1:" + listenPort + " (mode=" + config.mode + ", vpn=" + isVpnActive() + ")");

 final ServerSocket acceptSocket = ss;
     Thread t = new Thread(() -> {
         while (running) {
             try {
                 final Socket client = acceptSocket.accept();
                    client.setTcpNoDelay(true);
                    client.setKeepAlive(true);
                    ioPool.execute(() -> handleClient(client));
                } catch (IOException ignored) {
                    if (!running) break;
                }
            }
        }, "AgyBypass-Accept");
        t.setDaemon(true);
        t.start();
    }

    private synchronized void stopInternal() {
        running = false;
        unregisterNetworkWatcher();
        ServerSocket ss = serverSocket;
        serverSocket = null;
        if (ss != null) {
            try { ss.close(); } catch (IOException ignored) {}
        }
        routeCache.clear();
        dnsPool.shutdownNow();
        probePool.shutdownNow();
        ioPool.shutdownNow();
        log("Proxy stopped");
    }

    private void registerNetworkWatcher() {
        if (Build.VERSION.SDK_INT < 24 || appContext == null || netCallback != null) return;
        try {
            ConnectivityManager cm = (ConnectivityManager) appContext.getSystemService(Context.CONNECTIVITY_SERVICE);
            if (cm == null) return;
            ConnectivityManager.NetworkCallback cb = new ConnectivityManager.NetworkCallback() {
                @Override public void onAvailable(Network n) { onNetChange("available"); }
                @Override public void onLost(Network n) { onNetChange("lost"); }
                @Override public void onCapabilitiesChanged(Network n, NetworkCapabilities c) {
                    boolean vpn = c != null && c.hasTransport(NetworkCapabilities.TRANSPORT_VPN);
                    if (vpn != cachedVpn) {
                        cachedVpn = vpn;
                        vpnCheckedAt = System.currentTimeMillis();
                        routeCache.clear();
                        log("VPN changed -> " + vpn);
                    }
                }
            };
            cm.registerDefaultNetworkCallback(cb);
            netCallback = cb;
        } catch (Throwable ignored) {}
    }

    private void unregisterNetworkWatcher() {
        if (netCallback == null || appContext == null) return;
        try {
            ConnectivityManager cm = (ConnectivityManager) appContext.getSystemService(Context.CONNECTIVITY_SERVICE);
            if (cm != null) cm.unregisterNetworkCallback(netCallback);
        } catch (Throwable ignored) {}
        netCallback = null;
    }

    private void onNetChange(String ev) {
        vpnCheckedAt = 0L;
        routeCache.clear();
        log("Network " + ev + " (vpn=" + isVpnActive() + ")");
    }

    private boolean isVpnActive() {
        long now = System.currentTimeMillis();
        if (now - vpnCheckedAt < VPN_CACHE_MS) return cachedVpn;
        boolean vpn = detectVpn();
        cachedVpn = vpn;
        vpnCheckedAt = now;
        return vpn;
    }

    private boolean detectVpn() {
        Context ctx = appContext;
        if (ctx != null && Build.VERSION.SDK_INT >= 23) {
            try {
                ConnectivityManager cm = (ConnectivityManager) ctx.getSystemService(Context.CONNECTIVITY_SERVICE);
                if (cm != null) {
                    Network active = cm.getActiveNetwork();
                    if (active != null) {
                        NetworkCapabilities c = cm.getNetworkCapabilities(active);
                        if (c != null && c.hasTransport(NetworkCapabilities.TRANSPORT_VPN)) return true;
                    }
                }
            } catch (Throwable ignored) {}
        }
        try {
            Enumeration<NetworkInterface> ifs = NetworkInterface.getNetworkInterfaces();
            while (ifs != null && ifs.hasMoreElements()) {
                NetworkInterface nif = ifs.nextElement();
                if (!nif.isUp() || nif.isLoopback()) continue;
                String n = nif.getName();
                if (n == null) continue;
                String low = n.toLowerCase(Locale.ROOT);
                if (low.startsWith("tun") || low.startsWith("wg") || low.startsWith("ppp")
                        || low.startsWith("ipsec") || low.startsWith("utun") || low.startsWith("xfrm")) {
                    return true;
                }
            }
        } catch (Throwable ignored) {}
        return false;
    }

    private boolean shouldFallbackToDaily() {
        String primary = "cloudcode-pa.googleapis.com";
        String daily = "daily-cloudcode-pa.googleapis.com";
        String pIp = pickHostIpForPreflight(primary);
        if (pIp != null && probeHttpsHead(primary, pIp, PREFLIGHT_TIMEOUT_MS) >= 0) return false;
        String dIp = pickHostIpForPreflight(daily);
        return dIp != null && probeHttpsHead(daily, dIp, PREFLIGHT_TIMEOUT_MS) >= 0;
    }

    private String pickHostIpForPreflight(String host) {
        Config cfg = this.config;
        if ("vpn_only".equals(cfg.mode) || ("auto".equals(cfg.mode) && isVpnActive())) {
            List<InetAddress> addrs = resolveSystemBounded(host, PREFLIGHT_TIMEOUT_MS);
            for (InetAddress a : addrs) {
                if (a instanceof Inet4Address) return a.getHostAddress();
            }
            if (!addrs.isEmpty()) return addrs.get(0).getHostAddress();
        }
        return resolveSmartDns(host, false);
    }

    // -------------------------------------------------------------------------
    // HTTP CONNECT Handler
    // -------------------------------------------------------------------------

    private void handleClient(Socket client) {
        Socket upstream = null;
        try {
            client.setSoTimeout(HEADER_TIMEOUT_MS);
            BufferedInputStream in = new BufferedInputStream(client.getInputStream(), 16384);
            OutputStream out = client.getOutputStream();

            String reqLine = readLine(in);
            if (reqLine == null || reqLine.isEmpty()) return;
            String line;
            while ((line = readLine(in)) != null && !line.isEmpty()) {}

            String[] parts = reqLine.split(" ");
            if (parts.length < 2 || !"CONNECT".equalsIgnoreCase(parts[0])) {
                out.write("HTTP/1.1 405 Method Not Allowed\r\nConnection: close\r\n\r\n"
                        .getBytes(StandardCharsets.US_ASCII));
                out.flush();
                return;
            }

            String target = parts[1];
            String host;
            int port = 443;
            if (target.startsWith("[")) {
                int end = target.indexOf(']');
                if (end < 0) return;
                host = target.substring(1, end);
                if (end + 2 < target.length() && target.charAt(end + 1) == ':') {
                    port = Integer.parseInt(target.substring(end + 2));
                }
            } else {
                int colon = target.lastIndexOf(':');
                if (colon > 0) {
                    host = target.substring(0, colon);
                    port = Integer.parseInt(target.substring(colon + 1));
                } else {
                    host = target;
                }
            }
            if (port <= 0 || port > 65535 || host.isEmpty()) return;

            reloadConfig(false);
            upstream = connectUpstream(host.toLowerCase(Locale.ROOT), port);
            client.setSoTimeout(0);
            upstream.setSoTimeout(0);
            upstream.setTcpNoDelay(true);
            upstream.setKeepAlive(true);

            out.write("HTTP/1.1 200 Connection Established\r\n\r\n".getBytes(StandardCharsets.US_ASCII));
            out.flush();

            final Socket up = upstream;
            final AtomicBoolean done = new AtomicBoolean(false);
            Future<?> c2u = ioPool.submit(() -> { pipe(in, up); done.set(true); });
            pipe(up.getInputStream(), client);
            if (!done.get()) {
                try { c2u.get(2000, TimeUnit.MILLISECONDS); } catch (Exception ignored) { c2u.cancel(true); }
            }
        } catch (Exception e) {
            try {
                client.getOutputStream().write(
                        "HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n"
                                .getBytes(StandardCharsets.US_ASCII));
                client.getOutputStream().flush();
            } catch (IOException ignored) {}
        } finally {
            closeQuietly(upstream);
            closeQuietly(client);
        }
    }

    private Socket connectUpstream(String host, int port) throws IOException {
        Config cfg = this.config;
        boolean aiHost = (port == 443) && isAiHost(cfg, host);
        if (!aiHost || "direct".equals(cfg.mode)) {
            return connectDirect(host, port);
        }

        boolean vpn = isVpnActive();
        if ("vpn_only".equals(cfg.mode) || ("auto".equals(cfg.mode) && vpn)) {
            try {
                return connectDirect(host, port);
            } catch (IOException err) {
                if ("vpn_only".equals(cfg.mode)) throw err;
                log("VPN connect failed for " + host + " -> SmartDNS fallback");
            }
        }

        String ip = resolveSmartDns(host, false);
        if (ip != null) {
            try {
                Socket s = new Socket();
                s.connect(new InetSocketAddress(ip, port), CONNECT_TIMEOUT_MS);
                return s;
            } catch (IOException e) {
                routeCache.remove(host);
                String retry = resolveSmartDns(host, true);
                if (retry != null) {
                    Socket s = new Socket();
                    s.connect(new InetSocketAddress(retry, port), CONNECT_TIMEOUT_MS);
                    return s;
                }
            }
        }
        return connectDirect(host, port);
    }

    private Socket connectDirect(String host, int port) throws IOException {
        List<InetAddress> addrs = resolveSystemBounded(host, DOH_TIMEOUT_MS);
        IOException last = null;
        for (InetAddress a : addrs) {
            Socket s = new Socket();
            try {
                s.connect(new InetSocketAddress(a, port), CONNECT_TIMEOUT_MS);
                return s;
            } catch (IOException e) {
                closeQuietly(s);
                last = e;
            }
        }
        if (last != null) throw last;
        Socket s = new Socket();
        s.connect(new InetSocketAddress(host, port), CONNECT_TIMEOUT_MS);
        return s;
    }

    // -------------------------------------------------------------------------
    // Parallel SmartDNS DoH + Google CIDR Filter + TLS/HEAD Ranking
    // -------------------------------------------------------------------------

    private String resolveSmartDns(final String host, boolean force) {
        long now = System.currentTimeMillis();
        CachedRoute cached = routeCache.get(host);
        if (!force && cached != null) {
            if (now < cached.freshUntil) return cached.ip;
            if (now < cached.staleUntil) {
                if (refreshing.add(host)) {
                    ioPool.execute(() -> {
                        try { resolveSmartDnsSync(host, true); }
                        finally { refreshing.remove(host); }
                    });
                }
                return cached.ip;
            }
        }
        return resolveSmartDnsSync(host, force);
    }

    private String resolveSmartDnsSync(String host, boolean force) {
        Object lock = hostLocks.computeIfAbsent(host, k -> new Object());
        synchronized (lock) {
            long now = System.currentTimeMillis();
            CachedRoute existing = routeCache.get(host);
            if (!force && existing != null && now < existing.freshUntil) return existing.ip;

            String best = discoverBestIp(host);
            if (best == null) {
                try { Thread.sleep(1000L); } catch (InterruptedException ignored) {}
                best = discoverBestIp(host);
            }
            if (best != null) {
                routeCache.put(host, new CachedRoute(best, System.currentTimeMillis()));
                return best;
            }
            return existing != null ? existing.ip : null;
        }
    }

    private String discoverBestIp(final String host) {
        final Config cfg = this.config;
        List<Callable<List<String>>> dnsTasks = new ArrayList<>();

        // Include Android netd result if user configured Private DNS (DoT) to SmartDNS
        dnsTasks.add(() -> {
            List<String> out = new ArrayList<>();
            for (InetAddress a : resolveSystemBounded(host, DOH_TIMEOUT_MS)) {
                if (a instanceof Inet4Address) {
                    String ip = a.getHostAddress();
                    if (!isExcludedIpv4(ip)) out.add(ip);
                }
            }
            return out;
        });

        for (final DohProvider p : cfg.providers) {
            dnsTasks.add(() -> {
                List<String> out = new ArrayList<>();
                for (String ip : queryDohA(p, host)) {
                    if (!isExcludedIpv4(ip)) out.add(ip);
                }
                return out;
            });
        }

        Set<String> candidates = new LinkedHashSet<>();
        try {
            List<Future<List<String>>> res = probePool.invokeAll(
                    dnsTasks, DOH_TIMEOUT_MS + 1000L, TimeUnit.MILLISECONDS);
            for (Future<List<String>> f : res) {
                if (f.isCancelled()) continue;
                try {
                    List<String> ips = f.get();
                    if (ips != null) candidates.addAll(ips);
                } catch (Exception ignored) {}
            }
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
        if (candidates.isEmpty()) return null;

        List<Callable<Map.Entry<String, Long>>> probes = new ArrayList<>();
        for (final String ip : candidates) {
            probes.add(() -> new AbstractMap.SimpleImmutableEntry<>(ip, probeHttpsHead(host, ip, PROBE_TIMEOUT_MS)));
        }

        String bestIp = null;
        long bestRtt = Long.MAX_VALUE;
        try {
            List<Future<Map.Entry<String, Long>>> res = probePool.invokeAll(
                    probes, PROBE_TIMEOUT_MS + 1000L, TimeUnit.MILLISECONDS);
            for (Future<Map.Entry<String, Long>> f : res) {
                if (f.isCancelled()) continue;
                try {
                    Map.Entry<String, Long> e = f.get();
                    if (e != null && e.getValue() >= 0 && e.getValue() < bestRtt) {
                        bestRtt = e.getValue();
                        bestIp = e.getKey();
                    }
                } catch (Exception ignored) {}
            }
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }

        if (bestIp != null) {
            log("Selected " + host + " -> " + bestIp + " (" + bestRtt + " ms)");
        }
        return bestIp;
    }

    private List<InetAddress> resolveSystemBounded(final String host, int timeoutMs) {
        Future<InetAddress[]> f = dnsPool.submit(() -> InetAddress.getAllByName(host));
        try {
            InetAddress[] arr = f.get(timeoutMs, TimeUnit.MILLISECONDS);
            return arr != null ? Arrays.asList(arr) : Collections.emptyList();
        } catch (Exception ignored) {
            f.cancel(true);
            return Collections.emptyList();
        }
    }

    private static List<String> queryDohA(DohProvider p, String qname) {
        byte[] q = buildDnsAQuery(qname);
        for (String ip : p.bootstrapIps) {
            List<String> res = sendDoh(ip, p.host, p.path, q);
            if (!res.isEmpty()) return res;
        }
        return sendDoh(p.host, p.host, p.path, q);
    }

    private static List<String> sendDoh(String connectTarget, String sniHost, String path, byte[] query) {
        Socket tcp = null;
        SSLSocket ssl = null;
        try {
            tcp = new Socket();
            tcp.connect(new InetSocketAddress(connectTarget, 443), DOH_TIMEOUT_MS);
            tcp.setSoTimeout(DOH_TIMEOUT_MS);

            ssl = wrapTls(tcp, sniHost);
            String hdr = "POST " + path + " HTTP/1.1\r\nHost: " + sniHost
                    + "\r\nContent-Type: application/dns-message\r\nAccept: application/dns-message"
                    + "\r\nContent-Length: " + query.length + "\r\nConnection: close\r\n\r\n";
            OutputStream out = ssl.getOutputStream();
            out.write(hdr.getBytes(StandardCharsets.US_ASCII));
            out.write(query);
            out.flush();

            BufferedInputStream in = new BufferedInputStream(ssl.getInputStream());
            String status = readLine(in);
            if (status == null || !status.contains(" 200")) return Collections.emptyList();

            boolean chunked = false;
            int contentLen = -1;
            String line;
            while ((line = readLine(in)) != null && !line.isEmpty()) {
                String low = line.toLowerCase(Locale.ROOT);
                if (low.startsWith("transfer-encoding:") && low.contains("chunked")) chunked = true;
                else if (low.startsWith("content-length:")) {
                    try { contentLen = Integer.parseInt(line.substring(15).trim()); } catch (NumberFormatException ignored) {}
                }
            }
            byte[] body = chunked ? readChunked(in) : readBody(in, contentLen);
            return parseDnsARecords(body);
        } catch (Exception ignored) {
            return Collections.emptyList();
        } finally {
            closeQuietly(ssl);
            closeQuietly(tcp);
        }
    }

    private static long probeHttpsHead(String host, String ip, int timeoutMs) {
        long t0 = System.nanoTime();
        Socket tcp = null;
        SSLSocket ssl = null;
        try {
            tcp = new Socket();
            tcp.connect(new InetSocketAddress(ip, 443), timeoutMs);
            tcp.setSoTimeout(timeoutMs);

            ssl = wrapTls(tcp, host);
            String req = "HEAD / HTTP/1.1\r\nHost: " + host + "\r\nConnection: close\r\n\r\n";
            OutputStream out = ssl.getOutputStream();
            out.write(req.getBytes(StandardCharsets.US_ASCII));
            out.flush();

            BufferedInputStream in = new BufferedInputStream(ssl.getInputStream());
            String status = readLine(in);
            if (status == null || !status.startsWith("HTTP/")) return -1;
            String[] tok = status.split(" ");
            if (tok.length < 2) return -1;
            int code = Integer.parseInt(tok[1]);
            return (code >= 100 && code < 500) ? (System.nanoTime() - t0) / 1_000_000L : -1;
        } catch (Exception ignored) {
            return -1;
        } finally {
            closeQuietly(ssl);
            closeQuietly(tcp);
        }
    }

    private static SSLSocket wrapTls(Socket tcp, String sniHost) throws IOException {
        SSLSocketFactory sf = (SSLSocketFactory) SSLSocketFactory.getDefault();
        SSLSocket ssl = (SSLSocket) sf.createSocket(tcp, sniHost, 443, true);
        SSLParameters params = ssl.getSSLParameters();
        params.setServerNames(Collections.singletonList(new SNIHostName(sniHost)));
        params.setEndpointIdentificationAlgorithm("HTTPS");
        ssl.setSSLParameters(params);
        ssl.startHandshake();
        return ssl;
    }

    // -------------------------------------------------------------------------
    // Config & Logging ($HOME/.gemini/config/ru-bypass.json)
    // -------------------------------------------------------------------------

    private File configFile() {
        return filesDir == null ? null : new File(filesDir, ".gemini/config/ru-bypass.json");
    }

    private void ensureDefaultConfig() {
        File f = configFile();
        if (f == null || f.exists()) return;
        try {
            File p = f.getParentFile();
            if (p != null && !p.exists()) p.mkdirs();
            String json = "{\n"
                    + "  \"mode\": \"auto\",\n"
                    + "  \"force_daily\": false,\n"
                    + "  \"debug_log\": true,\n"
                    + "  \"doh\": [\n"
                    + "    {\"name\": \"dns-ai.ru\", \"host\": \"dns.dns-ai.ru\", \"path\": \"/dns-query\", \"bootstrap\": [\"45.151.102.219\", \"194.87.196.13\"]},\n"
                    + "    {\"name\": \"eu.geohide.ru\", \"host\": \"eu.geohide.ru\", \"path\": \"/dns-query\", \"bootstrap\": [\"217.60.245.219\", \"217.60.245.233\"]}\n"
                    + "  ]\n"
                    + "}\n";
            try (FileOutputStream fos = new FileOutputStream(f)) {
                fos.write(json.getBytes(StandardCharsets.UTF_8));
            }
        } catch (Exception ignored) {}
    }

    private void reloadConfig(boolean force) {
        long now = System.currentTimeMillis();
        if (!force && now - configCheckedAt < 5000L) return;
        configCheckedAt = now;
        File f = configFile();
        if (f == null || !f.isFile()) return;
        long mtime = f.lastModified();
        if (!force && mtime == configMtime) return;
        configMtime = mtime;
        try {
            byte[] raw = readFileBytes(f, 131072);
            JSONObject obj = new JSONObject(new String(raw, StandardCharsets.UTF_8));
            String mode = obj.optString("mode", "auto").toLowerCase(Locale.ROOT);
            if (!Arrays.asList("auto", "vpn_only", "smartdns_only", "direct").contains(mode)) mode = "auto";
            boolean forceDaily = obj.optBoolean("force_daily", false);
            boolean debugLog = obj.optBoolean("debug_log", true);

            List<DohProvider> provs = new ArrayList<>();
            JSONArray dohArr = obj.optJSONArray("doh");
            if (dohArr != null) {
                for (int i = 0; i < dohArr.length(); i++) {
                    JSONObject p = dohArr.optJSONObject(i);
                    if (p == null) continue;
                    String host = p.optString("host", "").trim();
                    if (host.isEmpty()) continue;
                    String name = p.optString("name", host);
                    String path = p.optString("path", "/dns-query");
                    JSONArray bs = p.optJSONArray("bootstrap");
                    List<String> bsList = new ArrayList<>();
                    if (bs != null) {
                        for (int j = 0; j < bs.length(); j++) {
                            String ip = bs.optString(j, "").trim();
                            if (!ip.isEmpty()) bsList.add(ip);
                        }
                    }
                    provs.add(new DohProvider(name, host, path, bsList.toArray(new String[0])));
                }
            }
            if (provs.isEmpty()) provs = DEFAULT_PROVIDERS;

            Set<String> suffixes = new HashSet<>(DEFAULT_AI_SUFFIXES);
            JSONArray extra = obj.optJSONArray("extra_domains");
            if (extra != null) {
                for (int i = 0; i < extra.length(); i++) {
                    String d = extra.optString(i, "").trim().toLowerCase(Locale.ROOT);
                    if (!d.isEmpty()) suffixes.add(d);
                }
            }
            config = new Config(mode, forceDaily, debugLog, provs, suffixes);
            routeCache.clear();
        } catch (Exception ignored) {}
    }

    private void log(String msg) {
        if (!config.debugLog || filesDir == null) return;
        synchronized (logLock) {
            try {
                File f = new File(filesDir, "logs/ru-bypass.log");
                File dir = f.getParentFile();
                if (dir != null && !dir.exists()) dir.mkdirs();
                if (f.exists() && f.length() > MAX_LOG_BYTES) {
                    File old = new File(filesDir, "logs/ru-bypass.log.1");
                    if (old.exists()) old.delete();
                    f.renameTo(old);
                }
                String ts = new SimpleDateFormat("HH:mm:ss", Locale.US).format(new Date());
                String line = "[" + ts + "] " + msg + "\n";
                try (FileOutputStream fos = new FileOutputStream(f, true)) {
                    fos.write(line.getBytes(StandardCharsets.UTF_8));
                }
            } catch (Exception ignored) {}
        }
    }

    // -------------------------------------------------------------------------
    // DNS Wire Format & Socket Utilities
    // -------------------------------------------------------------------------

    private static boolean isAiHost(Config cfg, String host) {
        for (String s : cfg.aiSuffixes) {
            if (host.equals(s) || host.endsWith("." + s)) return true;
        }
        return false;
    }

    private static byte[] buildDnsAQuery(String host) {
        ByteArrayOutputStream out = new ByteArrayOutputStream(64);
        int tx = DNS_TX.incrementAndGet() & 0xFFFF;
        out.write((tx >> 8) & 0xFF); out.write(tx & 0xFF);
        out.write(0x01); out.write(0x00); // RD=1
        out.write(0x00); out.write(0x01); // QDCOUNT=1
        out.write(0x00); out.write(0x00);
        out.write(0x00); out.write(0x00);
        out.write(0x00); out.write(0x00);
        for (String label : host.split("\\.")) {
            byte[] b = label.getBytes(StandardCharsets.US_ASCII);
            out.write(b.length);
            out.write(b, 0, b.length);
        }
        out.write(0x00);
        out.write(0x00); out.write(0x01); // QTYPE=A
        out.write(0x00); out.write(0x01); // QCLASS=IN
        return out.toByteArray();
    }

    private static List<String> parseDnsARecords(byte[] msg) {
        if (msg == null || msg.length < 12) return Collections.emptyList();
        int qd = ((msg[4] & 0xFF) << 8) | (msg[5] & 0xFF);
        int an = ((msg[6] & 0xFF) << 8) | (msg[7] & 0xFF);
        int off = 12;
        for (int i = 0; i < qd; i++) {
            off = skipDnsName(msg, off);
            if (off < 0 || off + 4 > msg.length) return Collections.emptyList();
            off += 4;
        }
        List<String> ips = new ArrayList<>();
        for (int i = 0; i < an; i++) {
            off = skipDnsName(msg, off);
            if (off < 0 || off + 10 > msg.length) break;
            int type = ((msg[off] & 0xFF) << 8) | (msg[off + 1] & 0xFF);
            int clazz = ((msg[off + 2] & 0xFF) << 8) | (msg[off + 3] & 0xFF);
            int rdLen = ((msg[off + 8] & 0xFF) << 8) | (msg[off + 9] & 0xFF);
            off += 10;
            if (off + rdLen > msg.length) break;
            if (type == 1 && clazz == 1 && rdLen == 4) {
                ips.add((msg[off] & 0xFF) + "." + (msg[off + 1] & 0xFF) + "."
                        + (msg[off + 2] & 0xFF) + "." + (msg[off + 3] & 0xFF));
            }
            off += rdLen;
        }
        return ips;
    }

    private static int skipDnsName(byte[] msg, int off) {
        int steps = 0;
        while (off < msg.length && steps++ < 128) {
            int len = msg[off] & 0xFF;
            if (len == 0) return off + 1;
            if ((len & 0xC0) == 0xC0) return (off + 2 <= msg.length) ? off + 2 : -1;
            off += 1 + len;
        }
        return -1;
    }

    private static int[] cidr(int a, int b, int c, int d, int p) {
        int ip = (a << 24) | (b << 16) | (c << 8) | d;
        int mask = p == 0 ? 0 : (0xFFFFFFFF << (32 - p));
        return new int[]{ip & mask, mask};
    }

    private static boolean isExcludedIpv4(String ipStr) {
        String[] p = ipStr.split("\\.");
        if (p.length != 4) return true;
        try {
            int ip = (Integer.parseInt(p[0]) << 24) | (Integer.parseInt(p[1]) << 16)
                    | (Integer.parseInt(p[2]) << 8) | Integer.parseInt(p[3]);
            for (int[] c : EXCLUDED_CIDRS) {
                if ((ip & c[1]) == c[0]) return true;
            }
            return false;
        } catch (NumberFormatException e) {
            return true;
        }
    }

    private static void pipe(InputStream src, Socket dst) {
        byte[] buf = new byte[16384];
        try {
            OutputStream out = dst.getOutputStream();
            int n;
            while ((n = src.read(buf)) != -1) {
                out.write(buf, 0, n);
                out.flush();
            }
            dst.shutdownOutput();
        } catch (IOException ignored) {}
    }

    private static String readLine(InputStream in) throws IOException {
        ByteArrayOutputStream buf = new ByteArrayOutputStream(128);
        int b;
        while ((b = in.read()) != -1) {
            if (b == '\n') break;
            if (b != '\r') buf.write(b);
            if (buf.size() > 8192) throw new IOException("Header line too long");
        }
        return (b == -1 && buf.size() == 0) ? null : new String(buf.toByteArray(), StandardCharsets.US_ASCII);
    }

    private static byte[] readBody(InputStream in, int length) throws IOException {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        byte[] buf = new byte[4096];
        int max = (length >= 0) ? Math.min(length, MAX_DOH_BODY) : MAX_DOH_BODY;
        int total = 0;
        while (total < max) {
            int n = in.read(buf, 0, Math.min(buf.length, max - total));
            if (n == -1) break;
            out.write(buf, 0, n);
            total += n;
        }
        return out.toByteArray();
    }

    private static byte[] readChunked(InputStream in) throws IOException {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        while (out.size() < MAX_DOH_BODY) {
            String line = readLine(in);
            if (line == null) break;
            int semi = line.indexOf(';');
            int sz = Integer.parseInt((semi >= 0 ? line.substring(0, semi) : line).trim(), 16);
            if (sz <= 0) break;
            out.write(readBody(in, Math.min(sz, MAX_DOH_BODY - out.size())));
            readLine(in);
        }
        return out.toByteArray();
    }

    private static byte[] readFileBytes(File f, int maxBytes) throws IOException {
        try (FileInputStream fis = new FileInputStream(f)) {
            return readBody(fis, maxBytes);
        }
    }

    private static void closeQuietly(Socket s) {
        if (s != null) {
            try { s.close(); } catch (IOException ignored) {}
        }
    }

    private static ThreadFactory daemonFactory(final String prefix) {
        final AtomicInteger id = new AtomicInteger(1);
        return r -> {
            Thread t = new Thread(r, prefix + "-" + id.getAndIncrement());
            t.setDaemon(true);
            return t;
        };
    }
}
'''

# =============================================================================
# 2. Extra binary patch group: patches/groups/ru_auth/module.py
#    (Port of antigravity-bypass-russia agy-arm64-v2 login check via pclntab)
# =============================================================================
RU_AUTH_INIT_PY = '"""Additional ARM64 login eligibility check group (agy-arm64-v2)."""\n'

RU_AUTH_MODULE_PY = r'''"""Additional ARM64 login eligibility check via Go pclntab (agy-arm64-v2).

Complements groups/gates on --region-bypass builds: inspects PersonalAuthValidator.Validate
and handleAuthResult.func1 (if present in the Go pclntab) and ensures any remaining
`LDRB W<r>, [X0, #8]` followed by a branch test on W<r> is forced to `MOV W<r>, #1`.
Never touches ChannelTrace or unrelated functions.
"""

import struct
import sys

from patch_lib import cli as _cli
from patch_lib import elf, module_base as mb, scan

GROUP_ID = "ru_auth"
GROUP = "ru_auth"
FILE = "ru_auth"
DESCRIPTION = "Ensure PersonalAuthValidator.Validate & handleAuthResult.func1 eligibility flags pass."
TAG = "patch_ru_auth"

TARGET_SUFFIXES = (
    "(*PersonalAuthValidator).Validate",
    "(*ServerBackend).handleAuthResult.func1",
)


def _iter_matching_funcs(data, pcln):
    ft = pcln["pcln_base"] + pcln["funcname_off"]
    pt = pcln["pcln_base"] + pcln["pcln_off"]
    nfunc = pcln["nfunc"]
    matches = []
    for i in range(nfunc):
        entry_off, func_off = struct.unpack_from("<II", data, pt + i * 8)
        try:
            _, name_off = struct.unpack_from("<Ii", data, pt + func_off)
        except struct.error:
            continue
        if name_off < 0:
            continue
        start = ft + name_off
        if start >= len(data):
            continue
        end = data.find(b"\x00", start)
        if end == -1:
            continue
        name = data[start:end].decode("latin1", "ignore")
        if any(name.endswith(sfx) for sfx in TARGET_SUFFIXES):
            size = (struct.unpack_from("<II", data, pt + (i + 1) * 8)[0] - entry_off) if i + 1 < nfunc else 0
            if size > 0:
                matches.append((name, entry_off, size))
    return matches


def _is_branch_on_reg(word, reg):
    # TBZ / TBNZ W<reg>, #0, imm  OR  CBZ / CBNZ W<reg>, imm
    if (word & 0x7E00001F) == (0x36000000 | reg):
        return True
    if (word & 0x7E00001F) == (0x34000000 | reg):
        return True
    return False


def _scan_body(body):
    raw_sites = []
    pat_sites = []
    for off in range(0, len(body) - 8 + 1, 4):
        w0, w1 = struct.unpack_from("<II", body, off)
        # LDRB Wt, [X0, #8] => 0x39402000 | reg
        if (w0 & 0xFFFFFFE0) == 0x39402000:
            reg = w0 & 0x1F
            if reg in (1, 2, 3) and _is_branch_on_reg(w1, reg):
                raw_sites.append((off, reg))
        # MOV Wt, #1 => 0x52800020 | reg
        elif (w0 & 0xFFFFFFE0) == 0x52800020:
            reg = w0 & 0x1F
            if reg in (1, 2, 3) and _is_branch_on_reg(w1, reg):
                pat_sites.append((off, reg))
    return raw_sites, pat_sites


def run(target_path, verify=False, dry_run=False, allow_missing=False, log=print):
    report = mb.new_report(GROUP_ID, GROUP, FILE, DESCRIPTION, offsets={})
    data = mb.read_target(target_path, report)
    if data is None:
        return False, report

    text = elf.parse_text_section(data, 0)
    pcln = scan.find_pclntab(data, 0, len(data)) if text is not None else None
    if text is None or pcln is None:
        report["state"] = "not-applicable"
        report["messages"].append("no primary Go pclntab")
        return True, report

    text_off, _ = text
    text_base = scan.resolve_text_base(data, 0, text_off, pcln)
    funcs = _iter_matching_funcs(data, pcln)

    raw_all = []
    pat_all = []
    for fname, entry_off, size in funcs:
        f_start = text_base + entry_off
        if f_start + size > len(data):
            continue
        raw_s, pat_s = _scan_body(bytes(data[f_start:f_start + size]))
        for rel, reg in raw_s:
            raw_all.append((fname, f_start + rel, reg))
        for rel, reg in pat_s:
            pat_all.append((fname, f_start + rel, reg))

    report["observed_counts"] = {
        "functions_matched": len(funcs),
        "raw": len(raw_all),
        "patched": len(pat_all),
    }
    report["offsets"] = {
        "raw": ["%s@%s(w%d)" % (n, hex(o), r) for n, o, r in raw_all],
        "patched": ["%s@%s(w%d)" % (n, hex(o), r) for n, o, r in pat_all],
    }

    if verify:
        ok = len(raw_all) == 0
        return mb.run_verify(report, ok, TAG, log,
                             detail=" (raw=%d patched=%d)" % (len(raw_all), len(pat_all))), report

    if not raw_all:
        state = "already" if pat_all else "not-applicable"
        report["state"] = state
        report["changed"] = 0
        log("[%s] %s (funcs=%d patched=%d)" % (TAG, state, len(funcs), len(pat_all)))
        return True, report

    for _, file_off, reg in raw_all:
        data[file_off:file_off + 4] = struct.pack("<I", 0x52800020 | reg)

    report["changed"] = len(raw_all)
    report["state"] = "dry-run" if dry_run else "patched"
    if dry_run:
        log("[%s] dry-run: would patch %d extra auth site(s)" % (TAG, len(raw_all)))
        return True, report

    mb.commit_write(target_path, data, log, TAG,
                    "patched %d extra auth site(s)" % len(raw_all))
    return True, report


if __name__ == "__main__":
    sys.exit(_cli.main(run))
'''


# =============================================================================
# 3. Repository Patching Helpers
# =============================================================================

def rel(path):
    return os.path.relpath(path, ROOT).replace("\\", "/")


def backup_file(path):
    if not os.path.isfile(path):
        return
    dst = os.path.join(BACKUP_DIR, rel(path))
    if os.path.exists(dst):
        return
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copy2(path, dst)


def find_file(root_sub, filename):
    base = os.path.join(ROOT, root_sub)
    if not os.path.isdir(base):
        return None
    for dirpath, _, filenames in os.walk(base):
        if filename in filenames:
            return os.path.join(dirpath, filename)
    return None


def read_text(path):
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def write_text(path, content):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(content)


def get_java_package(java_text):
    m = re.search(r"^\s*package\s+([a-zA-Z0-9_.]+)\s*;", java_text, re.M)
    return m.group(1) if m else "com.agy.core"


def ensure_java_import(text, fqcn):
    pkg = get_java_package(text)
    target_pkg = fqcn.rsplit(".", 1)[0]
    if pkg == target_pkg or f"import {fqcn};" in text:
        return text
    return re.sub(
        r"(^\s*package\s+[a-zA-Z0-9_.]+\s*;\s*\n)",
        r"\1import " + fqcn + ";\n",
        text,
        count=1,
        flags=re.M,
    )


def install_ru_auth_group(dry_run=False):
    group_dir = os.path.join(ROOT, "patches", "groups", "ru_auth")
    init_p = os.path.join(group_dir, "__init__.py")
    mod_p = os.path.join(group_dir, "module.py")
    runner_p = os.path.join(ROOT, "patches", "patch_lib", "runner.py")

    if not os.path.isfile(runner_p):
        print("[WARN] patches/patch_lib/runner.py not found; skipping ru_auth group.")
        return

    if not dry_run:
        write_text(init_p, RU_AUTH_INIT_PY)
        write_text(mod_p, RU_AUTH_MODULE_PY)
    print(f"[OK] {'Would write' if dry_run else 'Wrote'} {rel(mod_p)}")

    txt = read_text(runner_p)
    changed = False
    if '("ru_auth", "ru_auth")' not in txt:
        old = '("eligibility", "gates"),'
        if old in txt:
            txt = txt.replace(old, old + '\n    ("ru_auth", "ru_auth"),', 1)
            changed = True
    if 'gid == "eligibility"' in txt:
        txt = txt.replace('gid == "eligibility"', 'gid in ("eligibility", "ru_auth")', 1)
        changed = True

    if changed:
        if not dry_run:
            backup_file(runner_p)
            write_text(runner_p, txt)
        print(f"[OK] {'Would patch' if dry_run else 'Patched'} {rel(runner_p)} (registered ru_auth under --region-bypass)")
    else:
        print(f"[OK] {rel(runner_p)} already registers ru_auth")


def install_java_proxy(dry_run=False):
    svc_path = find_file("app", "CoreServerService.java")
    if not svc_path:
        print("[ERROR] CoreServerService.java not found under app/!", file=sys.stderr)
        return False

    svc_txt = read_text(svc_path)
    svc_pkg = get_java_package(svc_txt)
    proxy_path = os.path.join(os.path.dirname(svc_path), "SmartDnsConnectProxy.java")
    proxy_fqcn = f"{svc_pkg}.SmartDnsConnectProxy"

    if not dry_run:
        write_text(proxy_path, JAVA_PROXY_SRC.replace("__PACKAGE__", svc_pkg))
    print(f"[OK] {'Would write' if dry_run else 'Wrote'} {rel(proxy_path)} (package {svc_pkg})")

    # Hook CoreServerService.java: start proxy in onCreate/onStartCommand, stop in onDestroy
    if MARKER not in svc_txt:
        patched = svc_txt
        start_hook = f"        SmartDnsConnectProxy.ensureStarted(this, getFilesDir()); /* {MARKER} */\n"
        stop_hook = f"        SmartDnsConnectProxy.stopShared(); /* {MARKER} */\n"

        m_create = re.search(r"(super\.onCreate\s*\(\s*\)\s*;\s*\n)", patched)
        if m_create:
            patched = patched[:m_create.end()] + start_hook + patched[m_create.end():]
        else:
            m_start = re.search(r"(public\s+int\s+onStartCommand\s*\([^)]*\)\s*\{\s*\n)", patched)
            if m_start:
                patched = patched[:m_start.end()] + start_hook + patched[m_start.end():]
            else:
                print(f"[WARN] Could not auto-locate onCreate/onStartCommand in {rel(svc_path)}")
                print(f"       Add manually: SmartDnsConnectProxy.ensureStarted(this, getFilesDir());")

        m_destroy = re.search(r"(super\.onDestroy\s*\(\s*\)\s*;\s*\n)", patched)
        if m_destroy:
            patched = patched[:m_destroy.start()] + stop_hook + patched[m_destroy.start():]
        else:
            m_dhead = re.search(r"(public\s+void\s+onDestroy\s*\(\s*\)\s*\{\s*\n)", patched)
            if m_dhead:
                patched = patched[:m_dhead.end()] + stop_hook + patched[m_dhead.end():]

        if patched != svc_txt:
            if not dry_run:
                backup_file(svc_path)
                write_text(svc_path, patched)
            print(f"[OK] {'Would patch' if dry_run else 'Patched'} {rel(svc_path)}")
    else:
        print(f"[OK] {rel(svc_path)} already hooked")

    # Hook CoreEnvironment.java (or CoreLauncher.java fallback)
    env_candidates = [
        find_file("app", "CoreEnvironment.java"),
        find_file("app", "CoreLauncher.java"),
    ]
    env_hooked = False
    for env_path in [p for p in env_candidates if p]:
        txt = read_text(env_path)
        if MARKER in txt:
            print(f"[OK] {rel(env_path)} already hooked")
            env_hooked = True
            break

        patched = ensure_java_import(txt, proxy_fqcn)
        # Strategy A: method returning Map<String, String> -> inject right before `return <var>;`
        map_ret = re.search(
            r"(Map\s*<\s*String\s*,\s*String\s*>\s+\w+\s*\([^)]*\)\s*(?:throws\s+[^{]+)?\{[\s\S]*?)([ \t]*return\s+([a-zA-Z_][a-zA-Z0-9_]*)\s*;)",
            patched,
        )
        if map_ret:
            var_name = map_ret.group(3)
            indent = re.match(r"([ \t]*)", map_ret.group(2)).group(1)
            inject = f"{indent}SmartDnsConnectProxy.applyToEnv({var_name}); /* {MARKER} */\n"
            pos = map_ret.start(2)
            patched = patched[:pos] + inject + patched[pos:]
            env_hooked = True
        else:
            # Strategy B: ProcessBuilder.environment() assignment
            pb_env = re.search(
                r"((?:Map\s*<\s*String\s*,\s*String\s*>\s+)?([a-zA-Z_][a-zA-Z0-9_]*)\s*=\s*[a-zA-Z0-9_.]+\.environment\s*\(\s*\)\s*;\s*\n)",
                patched,
            )
            if pb_env:
                var_name = pb_env.group(2)
                inject = f"        SmartDnsConnectProxy.applyToEnv({var_name}); /* {MARKER} */\n"
                patched = patched[:pb_env.end()] + inject + patched[pb_env.end():]
                env_hooked = True

        if env_hooked:
            if not dry_run:
                backup_file(env_path)
                write_text(env_path, patched)
            print(f"[OK] {'Would patch' if dry_run else 'Patched'} {rel(env_path)}")
            break

    if not env_hooked:
        print("[WARN] Could not auto-hook CoreEnvironment/CoreLauncher.", file=sys.stderr)
        print("       Add `SmartDnsConnectProxy.applyToEnv(env);` where the core process env Map is built.")
    return True


def patch_bus_net(dry_run=False):
    net_sh = os.path.join(ROOT, "bus", "modules", "40-net.sh")
    if not os.path.isfile(net_sh):
        return
    txt = read_text(net_sh)
    if MARKER in txt:
        print(f"[OK] {rel(net_sh)} already patched")
        return

    # Guard any unconditional `unset ... HTTPS_PROXY` so our bypass proxy survives bus setup
    new_txt, count = re.subn(
        r'^([ \t]*)(unset\s+[^\n]*(?:HTTPS_PROXY|https_proxy)[^\n]*)$',
        rf'\1[ -z "${{AGY_RU_BYPASS_PROXY:-}}" ] && \2 # {MARKER}',
        txt,
        flags=re.M,
    )
    if count > 0:
        if not dry_run:
            backup_file(net_sh)
            write_text(net_sh, new_txt)
        print(f"[OK] {'Would patch' if dry_run else 'Patched'} {rel(net_sh)} (preserved AGY_RU_BYPASS_PROXY)")
    else:
        print(f"[OK] {rel(net_sh)} does not clear HTTPS_PROXY (no changes needed)")


def patch_manifest(dry_run=False):
    manifest = find_file("app", "AndroidManifest.xml")
    if not manifest:
        return
    txt = read_text(manifest)
    perm = "android.permission.ACCESS_NETWORK_STATE"
    if perm in txt:
        print(f"[OK] {rel(manifest)} already has {perm}")
        return
    m = re.search(r"(<uses-permission\b[^>]*/>)", txt)
    if m:
        line = f'\n    <uses-permission android:name="{perm}" /> <!-- {MARKER} -->'
        new_txt = txt[:m.end()] + line + txt[m.end():]
        if not dry_run:
            backup_file(manifest)
            write_text(manifest, new_txt)
        print(f"[OK] {'Would patch' if dry_run else 'Patched'} {rel(manifest)} (+{perm})")


def patch_default_bypass_in_build_sh(dry_run=False):
    build_sh = os.path.join(ROOT, "build.sh")
    if not os.path.isfile(build_sh):
        return
    txt = read_text(build_sh)
    if f"{MARKER}_DEFAULT" in txt:
        print("[OK] build.sh already defaults to --region-bypass")
        return
    new_txt = txt
    # Flip common default flags in build.sh (`REGION_BYPASS=0` / `SKIP_GATES=1`)
    new_txt, n1 = re.subn(r'^(REGION_BYPASS=)(?:0|false)\b', rf'\g<1>1 # {MARKER}_DEFAULT', new_txt, count=1, flags=re.M)
    new_txt, n2 = re.subn(r'^(SKIP_GATES=)(?:1|true)\b', rf'\g<1>0 # {MARKER}_DEFAULT', new_txt, count=1, flags=re.M)
    if n1 + n2 > 0:
        if not dry_run:
            backup_file(build_sh)
            write_text(build_sh, new_txt)
        print(f"[OK] {'Would patch' if dry_run else 'Patched'} build.sh (enabled --region-bypass by default)")
    else:
        print("[INFO] build.sh uses a custom flag parser; just build with: bash build.sh --region-bypass")


def run_check():
    print("=== Checking RU Bypass integration ===")
    install_ru_auth_group(dry_run=True)
    install_java_proxy(dry_run=True)
    patch_bus_net(dry_run=True)
    patch_manifest(dry_run=True)

    core_bin = os.path.join(ROOT, "core", "language_server")
    runner = os.path.join(ROOT, "patches", "patch_runner.py")
    if os.path.isfile(core_bin) and os.path.isfile(runner):
        print("\n=== Dry-run binary patch audit against core/language_server ===")
        res = subprocess.run([sys.executable, runner, core_bin, "--dry-run", "--no-manifest"])
        return res.returncode
    print("\n[INFO] core/language_server not found locally; skipped binary dry-run.")
    return 0


def run_rollback():
    if os.path.isdir(BACKUP_DIR):
        for dirpath, _, filenames in os.walk(BACKUP_DIR):
            for name in filenames:
                src = os.path.join(dirpath, name)
                rel_p = os.path.relpath(src, BACKUP_DIR)
                dst = os.path.join(ROOT, rel_p)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copy2(src, dst)
                print(f"[RESTORED] {rel(dst)}")
        shutil.rmtree(BACKUP_DIR)

    ru_auth_dir = os.path.join(ROOT, "patches", "groups", "ru_auth")
    if os.path.isdir(ru_auth_dir):
        shutil.rmtree(ru_auth_dir)
        print(f"[REMOVED] {rel(ru_auth_dir)}")

    proxy_java = find_file("app", "SmartDnsConnectProxy.java")
    if proxy_java and os.path.isfile(proxy_java):
        os.remove(proxy_java)
        print(f"[REMOVED] {rel(proxy_java)}")

    print("[DONE] Clean rollback complete.")
    return 0


def main():
    ap = argparse.ArgumentParser(description="Integrate RU Bypass into Antigravity Android fork.")
    ap.add_argument("--default-bypass", action="store_true", help="Make plain `bash build.sh` include --region-bypass")
    ap.add_argument("--check", action="store_true", help="Dry-run verification without modifying files")
    ap.add_argument("--rollback", action="store_true", help="Restore original repository files")
    args = ap.parse_args()

    if args.rollback:
        return run_rollback()
    if args.check:
        return run_check()

    print("=== Applying RU Bypass (account + VPN/SmartDNS proxy) ===")
    install_ru_auth_group(dry_run=False)
    if not install_java_proxy(dry_run=False):
        return 1
    patch_bus_net(dry_run=False)
    patch_manifest(dry_run=False)
    if args.default_bypass:
        patch_default_bypass_in_build_sh(dry_run=False)

    print("\n=== Done! Next steps ===")
    print("1. Build APK:   bash build.sh --region-bypass")
    print("2. Output APK:  dist/antigravity-bypass.apk")
    print("3. Runtime cfg: $HOME/.gemini/config/ru-bypass.json  (logs: $HOME/logs/ru-bypass.log)")
    print("   Modes: \"auto\" (VPN+DNS friendly, auto SmartDNS fallback), \"vpn_only\", \"smartdns_only\", \"direct\"")
    return 0


if __name__ == "__main__":
    sys.exit(main())
