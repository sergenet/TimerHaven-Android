package com.sergenet.TimerHavenApp

import android.content.Context
import android.content.res.Configuration
import java.util.Locale

/**
 * The language chosen on the page lives in localStorage ("timerhavenLang"), but the native
 * chrome - the overflow menu, its dialogs and its toasts - resolves strings from the device
 * locale. Android has no idea the page switched language, so those items stayed English.
 *
 * The page reports its choice through [WebViewActivity.JSBridge.onLanguageChanged]; the value
 * is kept here and used to look up strings against an explicitly configured context.
 */
object NativeLocale {

    private const val PREFS = "timerhaven_native"
    private const val KEY_LANG = "app_lang"

    /** Languages the page offers and res/values-<code>/ carries strings for. */
    private val SUPPORTED = setOf("en", "de", "es", "fr", "el", "ru", "ar")

    /** The language the page is showing right now, defaulting to English. */
    fun current(context: Context): String =
        normalize(prefs(context).getString(KEY_LANG, null)) ?: "en"

    /**
     * Records the page's language. Returns true only when a supported, different language was
     * stored, so callers can skip work on every page load.
     */
    fun update(context: Context, tag: String?): Boolean {
        val lang = normalize(tag) ?: return false
        val prefs = prefs(context)
        if (prefs.getString(KEY_LANG, null) == lang) return false
        prefs.edit().putString(KEY_LANG, lang).apply()
        return true
    }

    /** A context whose resources follow the page's language instead of the device's. */
    fun context(base: Context): Context {
        val config = Configuration(base.resources.configuration)
        config.setLocale(Locale.forLanguageTag(current(base)))
        return base.createConfigurationContext(config)
    }

    fun string(base: Context, resId: Int): String = context(base).getString(resId)

    private fun normalize(tag: String?): String? {
        val code = tag?.trim()?.trim('"')?.lowercase()?.take(2) ?: return null
        return if (code in SUPPORTED) code else null
    }

    private fun prefs(context: Context) =
        context.applicationContext.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
}
