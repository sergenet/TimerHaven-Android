package com.sergenet.TimerHavenApp

import android.content.Context
import android.content.Intent
import android.os.Bundle
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.google.firebase.auth.FirebaseAuth
import com.google.firebase.auth.ktx.auth
import com.google.firebase.ktx.Firebase

class SettingsActivity : ComponentActivity() {

    private lateinit var auth: FirebaseAuth

    /**
     * Set when the account or the subscription changed. Handed back to the caller so
     * the open WebView can re-run its sync bootstrap instead of waiting for the next
     * page load (sync only starts when a page asks the bridge for it).
     */
    private var accountChanged = false

    private val accountEmail = mutableStateOf<String?>(null)
    private val isPro = mutableStateOf(false)

    /** Previous Pro state, so buying it from the paywall also counts as a change. */
    private var knownPro: Boolean? = null

    private val signInLauncher = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult()
    ) { result ->
        if (result.resultCode == RESULT_OK) accountChanged = true
        refreshAccount()
    }

    /**
     * Compose resolves every string from this activity's resources, so the language picked on the
     * page has to be applied to the activity itself. Without this the whole screen stayed English
     * for a user running the app in Greek.
     */
    override fun attachBaseContext(newBase: Context) {
        super.attachBaseContext(NativeLocale.context(newBase))
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        auth = Firebase.auth
        refreshAccount()

        setContent {
            MaterialTheme {
                SettingsScreen(
                    accountEmail = accountEmail.value,
                    isPro = isPro.value,
                    onSignIn = {
                        signInLauncher.launch(Intent(this, AuthActivity::class.java))
                    },
                    onSignOut = {
                        // Drop the listeners before signing out: they are bound to the
                        // current uid and would keep firing for a signed-out session.
                        CloudSyncManager(this).disableRealtimeSync()
                        auth.signOut()
                        accountChanged = true
                        refreshAccount()
                        Toast.makeText(
                            this,
                            NativeLocale.string(this, R.string.settings_toast_signed_out),
                            Toast.LENGTH_LONG
                        ).show()
                    },
                    onUpgrade = {
                        startActivity(Intent(this, PaywallActivity::class.java))
                    },
                    onThemeSelected = { themeId ->
                        if (ThemeManager.setTheme(this, themeId)) {
                            Toast.makeText(
                                this,
                                NativeLocale.string(this, R.string.settings_toast_theme_applied),
                                Toast.LENGTH_LONG
                            ).show()
                            finish()
                        } else {
                            // Theme is locked, redirect to paywall
                            startActivity(Intent(this, PaywallActivity::class.java))
                        }
                    },
                    onBack = { close() }
                )
            }
        }
    }

    override fun onResume() {
        super.onResume()
        // Pro can be bought while this screen sits in the back stack, and that decides
        // whether sync is actually allowed to run.
        refreshAccount()
    }

    private fun refreshAccount() {
        val pro = SubscriptionManager.isPremiumActive(this)
        if (knownPro != null && knownPro != pro) accountChanged = true
        knownPro = pro

        accountEmail.value = auth.currentUser?.email
        isPro.value = pro
    }

    private fun close() {
        setResult(if (accountChanged) RESULT_OK else RESULT_CANCELED)
        finish()
    }
}

@Composable
fun SettingsScreen(
    accountEmail: String?,
    isPro: Boolean,
    onSignIn: () -> Unit,
    onSignOut: () -> Unit,
    onUpgrade: () -> Unit,
    onThemeSelected: (String) -> Unit,
    onBack: () -> Unit
) {
    val context = LocalContext.current
    val themes = remember { ThemeManager.getAvailableThemes(context) }
    val currentTheme = remember { mutableStateOf(ThemeManager.getSelectedTheme(context)) }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .padding(16.dp)
    ) {
        // Header
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically
        ) {
            TextButton(onClick = onBack) {
                Text(stringResource(R.string.settings_back))
            }
            Text(
                text = stringResource(R.string.action_settings),
                style = MaterialTheme.typography.headlineMedium,
                fontWeight = FontWeight.Bold
            )
            Spacer(modifier = Modifier.width(60.dp))
        }

        Spacer(modifier = Modifier.height(24.dp))

        // Scrolls so the account card and four themes both fit on short screens.
        LazyColumn(modifier = Modifier.weight(1f)) {
            item {
                AccountSection(
                    accountEmail = accountEmail,
                    isPro = isPro,
                    onSignIn = onSignIn,
                    onSignOut = onSignOut,
                    onUpgrade = onUpgrade
                )

                Spacer(modifier = Modifier.height(28.dp))

                Text(
                    text = stringResource(R.string.settings_theme_heading),
                    style = MaterialTheme.typography.titleLarge,
                    fontWeight = FontWeight.Bold
                )

                Spacer(modifier = Modifier.height(16.dp))
            }

            items(themes) { theme ->
                ThemeItem(
                    theme = theme,
                    isSelected = theme.id == currentTheme.value,
                    onClick = {
                        currentTheme.value = theme.id
                        onThemeSelected(theme.id)
                    }
                )
                Spacer(modifier = Modifier.height(12.dp))
            }
        }
    }
}

@Composable
fun AccountSection(
    accountEmail: String?,
    isPro: Boolean,
    onSignIn: () -> Unit,
    onSignOut: () -> Unit,
    onUpgrade: () -> Unit
) {
    Card(
        modifier = Modifier.fillMaxWidth(),
        shape = RoundedCornerShape(12.dp)
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .padding(16.dp)
        ) {
            Text(
                text = stringResource(R.string.settings_cloud_sync),
                fontSize = 18.sp,
                fontWeight = FontWeight.Bold
            )

            Spacer(modifier = Modifier.height(8.dp))

            if (accountEmail == null) {
                Text(
                    text = stringResource(R.string.settings_sign_in_desc),
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )
                Spacer(modifier = Modifier.height(12.dp))
                Button(
                    onClick = onSignIn,
                    modifier = Modifier.fillMaxWidth()
                ) {
                    Text(stringResource(R.string.settings_sign_in))
                }
                if (!isPro) {
                    Spacer(modifier = Modifier.height(8.dp))
                    Text(
                        text = stringResource(R.string.settings_sync_pro_only_short),
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                }
            } else {
                Text(
                    text = stringResource(R.string.settings_signed_in_as, accountEmail),
                    style = MaterialTheme.typography.bodyMedium,
                    fontWeight = FontWeight.Medium
                )
                Spacer(modifier = Modifier.height(6.dp))

                if (isPro) {
                    Text(
                        text = stringResource(R.string.settings_sync_on),
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                } else {
                    Text(
                        text = stringResource(R.string.settings_sync_needs_pro),
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                    Spacer(modifier = Modifier.height(12.dp))
                    Button(
                        onClick = onUpgrade,
                        modifier = Modifier.fillMaxWidth()
                    ) {
                        Text(stringResource(R.string.action_upgrade))
                    }
                }

                Spacer(modifier = Modifier.height(4.dp))
                TextButton(onClick = onSignOut) {
                    Text(stringResource(R.string.settings_sign_out))
                }
            }
        }
    }
}

@Composable
fun ThemeItem(
    theme: ThemeManager.ThemeOption,
    isSelected: Boolean,
    onClick: () -> Unit
) {
    Card(
        modifier = Modifier
            .fillMaxWidth()
            .clickable(onClick = onClick),
        shape = RoundedCornerShape(12.dp),
        colors = CardDefaults.cardColors(
            containerColor = if (isSelected)
                MaterialTheme.colorScheme.primaryContainer
            else
                MaterialTheme.colorScheme.surface
        )
    ) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(16.dp),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically
        ) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(
                    text = stringResource(theme.nameRes),
                    fontSize = 18.sp,
                    fontWeight = if (isSelected) FontWeight.Bold else FontWeight.Normal
                )

                if (theme.isLocked) {
                    Spacer(modifier = Modifier.width(8.dp))
                    Text(
                        // A product name, so it stays the same in every language.
                        text = "PRO",
                        fontSize = 12.sp,
                        fontWeight = FontWeight.Bold,
                        color = Color.White,
                        modifier = Modifier
                            .background(
                                Color(0xFFFF6B00),
                                shape = RoundedCornerShape(4.dp)
                            )
                            .padding(horizontal = 8.dp, vertical = 4.dp)
                    )
                }
            }

            if (isSelected) {
                Text("✓", fontSize = 20.sp, color = MaterialTheme.colorScheme.primary)
            }
        }
    }
}
