package com.sergenet.TimerHavenApp

import android.content.Context
import android.os.Bundle
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import com.google.firebase.auth.FirebaseAuth
import com.google.firebase.auth.ktx.auth
import com.google.firebase.ktx.Firebase

class AuthActivity : ComponentActivity() {
    private lateinit var auth: FirebaseAuth

    /** Compose reads strings from this activity, so give it the language picked on the page. */
    override fun attachBaseContext(newBase: Context) {
        super.attachBaseContext(NativeLocale.context(newBase))
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        
        // Initialize Firebase Auth
        auth = Firebase.auth
        
        // Already signed in (Firebase keeps the session): nothing to ask, just report
        // success to the caller so it can pick the account up.
        if (auth.currentUser != null) {
            finishWithResult()
            return
        }

        setContent {
            MaterialTheme {
                var isSignUp by remember { mutableStateOf(false) }
                
                Surface(
                    modifier = Modifier.fillMaxSize(),
                    color = MaterialTheme.colorScheme.background
                ) {
                    if (isSignUp) {
                        SignUpScreen(
                            onSignUpClick = { email, password -> signUp(email, password) },
                            onSwitchToSignIn = { isSignUp = false }
                        )
                    } else {
                        SignInScreen(
                            onSignInClick = { email, password -> signIn(email, password) },
                            onSwitchToSignUp = { isSignUp = true }
                        )
                    }
                }
            }
        }
    }

    private fun signIn(email: String, password: String) {
        if (email.isBlank() || password.isBlank()) {
            toast(R.string.auth_err_enter_credentials, Toast.LENGTH_SHORT)
            return
        }

        auth.signInWithEmailAndPassword(email, password)
            .addOnCompleteListener(this) { task ->
                if (task.isSuccessful) {
                    toast(R.string.auth_toast_signed_in, Toast.LENGTH_SHORT)
                    finishWithResult()
                } else {
                    // Firebase's own message stays in the system language, so translate the part
                    // we own and append the server detail for support.
                    Toast.makeText(
                        this,
                        NativeLocale.string(this, R.string.auth_err_sign_in)
                            .format(task.exception?.message ?: ""),
                        Toast.LENGTH_LONG
                    ).show()
                }
            }
    }

    private fun signUp(email: String, password: String) {
        if (email.isBlank() || password.isBlank()) {
            toast(R.string.auth_err_enter_credentials, Toast.LENGTH_SHORT)
            return
        }

        if (password.length < 6) {
            toast(R.string.auth_err_password_short, Toast.LENGTH_SHORT)
            return
        }

        auth.createUserWithEmailAndPassword(email, password)
            .addOnCompleteListener(this) { task ->
                if (task.isSuccessful) {
                    toast(R.string.auth_toast_signed_up, Toast.LENGTH_SHORT)
                    finishWithResult()
                } else {
                    Toast.makeText(
                        this,
                        NativeLocale.string(this, R.string.auth_err_sign_up)
                            .format(task.exception?.message ?: ""),
                        Toast.LENGTH_LONG
                    ).show()
                }
            }
    }

    private fun toast(resId: Int, duration: Int) {
        Toast.makeText(this, NativeLocale.string(this, resId), duration).show()
    }

    /**
     * Hand the result back to whoever opened this screen. It used to relaunch
     * MainActivity, which threw the user out of Settings and built a second WebView
     * just to report that they had signed in.
     */
    private fun finishWithResult() {
        setResult(RESULT_OK)
        finish()
    }
}

@Composable
fun SignInScreen(
    onSignInClick: (String, String) -> Unit,
    onSwitchToSignUp: () -> Unit
) {
    var email by remember { mutableStateOf("") }
    var password by remember { mutableStateOf("") }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .padding(24.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.Center
    ) {
        Text(
            text = stringResource(R.string.auth_welcome),
            style = MaterialTheme.typography.headlineMedium,
            modifier = Modifier.padding(bottom = 32.dp)
        )

        OutlinedTextField(
            value = email,
            onValueChange = { email = it },
            label = { Text(stringResource(R.string.auth_email)) },
            modifier = Modifier
                .fillMaxWidth()
                .padding(bottom = 16.dp),
            singleLine = true
        )

        OutlinedTextField(
            value = password,
            onValueChange = { password = it },
            label = { Text(stringResource(R.string.auth_password)) },
            visualTransformation = PasswordVisualTransformation(),
            modifier = Modifier
                .fillMaxWidth()
                .padding(bottom = 24.dp),
            singleLine = true
        )

        Button(
            onClick = { onSignInClick(email, password) },
            modifier = Modifier
                .fillMaxWidth()
                .height(50.dp)
        ) {
            Text(stringResource(R.string.auth_sign_in_action))
        }

        Spacer(modifier = Modifier.height(24.dp))

        TextButton(onClick = onSwitchToSignUp) {
            Text(stringResource(R.string.auth_switch_to_sign_up))
        }
    }
}

@Composable
fun SignUpScreen(
    onSignUpClick: (String, String) -> Unit,
    onSwitchToSignIn: () -> Unit
) {
    var email by remember { mutableStateOf("") }
    var password by remember { mutableStateOf("") }
    var confirmPassword by remember { mutableStateOf("") }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .padding(24.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.Center
    ) {
        Text(
            text = stringResource(R.string.auth_create_title),
            style = MaterialTheme.typography.headlineMedium,
            modifier = Modifier.padding(bottom = 32.dp)
        )

        OutlinedTextField(
            value = email,
            onValueChange = { email = it },
            label = { Text(stringResource(R.string.auth_email)) },
            modifier = Modifier
                .fillMaxWidth()
                .padding(bottom = 16.dp),
            singleLine = true
        )

        OutlinedTextField(
            value = password,
            onValueChange = { password = it },
            label = { Text(stringResource(R.string.auth_password_min)) },
            visualTransformation = PasswordVisualTransformation(),
            modifier = Modifier
                .fillMaxWidth()
                .padding(bottom = 16.dp),
            singleLine = true
        )

        OutlinedTextField(
            value = confirmPassword,
            onValueChange = { confirmPassword = it },
            label = { Text(stringResource(R.string.auth_confirm_password)) },
            visualTransformation = PasswordVisualTransformation(),
            modifier = Modifier
                .fillMaxWidth()
                .padding(bottom = 24.dp),
            singleLine = true
        )

        Button(
            onClick = {
                if (password == confirmPassword) {
                    onSignUpClick(email, password)
                }
            },
            modifier = Modifier
                .fillMaxWidth()
                .height(50.dp),
            enabled = password.isNotBlank() && password == confirmPassword
        ) {
            Text(stringResource(R.string.auth_create_action))
        }

        Spacer(modifier = Modifier.height(24.dp))

        TextButton(onClick = onSwitchToSignIn) {
            Text(stringResource(R.string.auth_switch_to_sign_in))
        }
    }
}
