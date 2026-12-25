package com.phisher98.cf;

import java.util.Collections;
import java.util.List;
import kotlin.Unit;
import kotlin.jvm.functions.Function0;
import kotlin.jvm.functions.Function1;
import kotlin.jvm.functions.Function2;
import kotlin.jvm.functions.Function3;
import kotlin.jvm.internal.DefaultConstructorMarker;

/**
 * The site description plugins hand to {@link CfSilentSolver}. Compiled plugins call its constructors by their exact
 * signature, defaults included, and the author adds parameters over time. Java, so that every published form can stand
 * side by side: a plugin asking for one that is missing fails on all of its pages.
 */
public final class CfSite {
    public static final int $stable = 0;

    private final String name;
    private final List<String> extraHosts;
    private final boolean clearAllSiteCookies;
    private final boolean followRedirectHost;
    private final Function2<String, String, Boolean> isDestination;
    private final Function0<Boolean> silentEnabled;
    private final Function3<String, String, String, Unit> onSolved;
    private final String title;
    private final String subtitle;
    private final String waitingText;
    private final String touchHint;
    private final String tvHint;
    private final Function1<String, Boolean> doneWhen;
    private final String userAgent;
    private final boolean elementNavigation;
    private final boolean nativeKeys;

    public CfSite(String name, List<String> extraHosts, boolean clearAllSiteCookies, boolean followRedirectHost,
                  Function2<? super String, ? super String, Boolean> isDestination, Function0<Boolean> silentEnabled,
                  Function3<? super String, ? super String, ? super String, Unit> onSolved,
                  String title, String subtitle, String waitingText, String touchHint, String tvHint,
                  Function1<? super String, Boolean> doneWhen, String userAgent,
                  boolean elementNavigation, boolean nativeKeys) {
        this(name, extraHosts, clearAllSiteCookies, followRedirectHost, isDestination, silentEnabled, onSolved,
            title, subtitle, waitingText, touchHint, tvHint, doneWhen, userAgent, elementNavigation, nativeKeys, 0, null);
    }

    /** What Kotlin calls when some arguments are left out: bit n of {@code mask} is set for parameter n. */
    @SuppressWarnings("unchecked")
    public CfSite(String name, List<String> extraHosts, boolean clearAllSiteCookies, boolean followRedirectHost,
                  Function2 isDestination, Function0 silentEnabled, Function3 onSolved,
                  String title, String subtitle, String waitingText, String touchHint, String tvHint,
                  Function1 doneWhen, String userAgent, boolean elementNavigation, boolean nativeKeys,
                  int mask, DefaultConstructorMarker marker) {
        this.name = name;
        this.extraHosts = (mask & 2) != 0 ? Collections.emptyList() : extraHosts;
        this.clearAllSiteCookies = (mask & 4) == 0 && clearAllSiteCookies;
        this.followRedirectHost = (mask & 8) == 0 && followRedirectHost;
        this.isDestination = (mask & 16) != 0 ? (from, to) -> false : isDestination;
        this.silentEnabled = (mask & 32) != 0 ? () -> true : silentEnabled;
        this.onSolved = (mask & 64) != 0 ? null : onSolved;
        this.title = (mask & 128) != 0 ? "" : title;
        this.subtitle = (mask & 256) != 0 ? null : subtitle;
        this.waitingText = (mask & 512) != 0 ? "" : waitingText;
        this.touchHint = (mask & 1024) != 0 ? null : touchHint;
        this.tvHint = (mask & 2048) != 0 ? null : tvHint;
        this.doneWhen = (mask & 4096) != 0 ? null : doneWhen;
        this.userAgent = (mask & 8192) != 0 ? null : userAgent;
        this.elementNavigation = (mask & 16384) == 0 && elementNavigation;
        this.nativeKeys = (mask & 32768) == 0 && nativeKeys;
    }

    /** The first published form. */
    public CfSite(String name, List<String> extraHosts, boolean clearAllSiteCookies, boolean followRedirectHost,
                  Function2<? super String, ? super String, Boolean> isDestination, Function0<Boolean> silentEnabled,
                  Function3<? super String, ? super String, ? super String, Unit> onSolved) {
        this(name, extraHosts, clearAllSiteCookies, followRedirectHost, isDestination, silentEnabled, onSolved, 0, null);
    }

    public CfSite(String name, List<String> extraHosts, boolean clearAllSiteCookies, boolean followRedirectHost,
                  Function2 isDestination, Function0 silentEnabled, Function3 onSolved,
                  int mask, DefaultConstructorMarker marker) {
        this(name, extraHosts, clearAllSiteCookies, followRedirectHost || (mask & 8) != 0, isDestination, silentEnabled,
            onSolved, null, null, null, null, null, null, null, false, false, (mask & ~8) | 0xFF80, marker);
    }

    public String getName() { return name; }
    public List<String> getExtraHosts() { return extraHosts; }
    public boolean getClearAllSiteCookies() { return clearAllSiteCookies; }
    public boolean getFollowRedirectHost() { return followRedirectHost; }
    public Function2<String, String, Boolean> isDestination() { return isDestination; }
    public Function0<Boolean> getSilentEnabled() { return silentEnabled; }
    public Function3<String, String, String, Unit> getOnSolved() { return onSolved; }
    public String getTitle() { return title; }
    public String getSubtitle() { return subtitle; }
    public String getWaitingText() { return waitingText; }
    public String getTouchHint() { return touchHint; }
    public String getTvHint() { return tvHint; }
    public Function1<String, Boolean> getDoneWhen() { return doneWhen; }
    public String getUserAgent() { return userAgent; }
    public boolean getElementNavigation() { return elementNavigation; }
    public boolean getNativeKeys() { return nativeKeys; }
}
