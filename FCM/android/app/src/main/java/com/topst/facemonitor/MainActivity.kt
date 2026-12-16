package com.topst.facemonitor

import android.Manifest
import android.app.Activity
import android.app.NotificationChannel
import android.app.NotificationManager
import android.content.ClipData
import android.content.ClipboardManager
import android.content.SharedPreferences
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.view.Gravity
import android.widget.Button
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast

import com.google.firebase.messaging.FirebaseMessaging

class MainActivity : Activity() {

    private lateinit var fidText: TextView
    private lateinit var copyButton: Button
    private lateinit var prefs: SharedPreferences

    private var fid = ""

    private val listener =
        SharedPreferences.OnSharedPreferenceChangeListener { _, key ->
            if (key == "fid") {
                runOnUiThread {
                    updateFid()
                }
            }
        }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        prefs = getSharedPreferences("fcm", MODE_PRIVATE)

        val layout = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            setPadding(40, 40, 40, 40)
        }

        val title = TextView(this).apply {
            text = "너의 얼굴은"
            textSize = 28f
            gravity = Gravity.CENTER
        }

        fidText = TextView(this).apply {
            text = "FCM 등록 중..."
            textSize = 16f
            gravity = Gravity.CENTER
            setPadding(0, 40, 0, 40)
            setTextIsSelectable(true)
        }

        copyButton = Button(this).apply {
            text = "FID 복사"
            isEnabled = false

            setOnClickListener {
                copyFid()
            }
        }

        layout.addView(title)
        layout.addView(fidText)
        layout.addView(copyButton)

        setContentView(layout)

        createNotificationChannel()
        requestNotificationPermission()
        registerFcm()
    }

    override fun onStart() {
        super.onStart()

        prefs.registerOnSharedPreferenceChangeListener(listener)
        updateFid()
    }

    override fun onStop() {
        prefs.unregisterOnSharedPreferenceChangeListener(listener)
        super.onStop()
    }

    private fun updateFid() {

        fid = prefs.getString("fid", "") ?: ""

        if (fid.isNotEmpty()) {
            fidText.text = "FCM 등록 완료\n\nFID\n$fid"
            copyButton.isEnabled = true
        }
    }

    private fun registerFcm() {

        FirebaseMessaging.getInstance().register()
            .addOnCompleteListener { task ->

                if (!task.isSuccessful) {
                    fidText.text =
                        "FCM 등록 실패\n${task.exception?.message}"

                    copyButton.isEnabled = false
                }
            }
    }

    private fun copyFid() {

        val clipboard = getSystemService(
            ClipboardManager::class.java
        )

        clipboard.setPrimaryClip(
            ClipData.newPlainText("FID", fid)
        )

        Toast.makeText(
            this,
            "FID 복사 완료",
            Toast.LENGTH_SHORT
        ).show()
    }

    private fun createNotificationChannel() {

        val channel = NotificationChannel(
            "risk_alert",
            "위험 상태 알림",
            NotificationManager.IMPORTANCE_HIGH
        )

        getSystemService(
            NotificationManager::class.java
        ).createNotificationChannel(channel)
    }

    private fun requestNotificationPermission() {

        if (
            Build.VERSION.SDK_INT >= 33 &&
            checkSelfPermission(
                Manifest.permission.POST_NOTIFICATIONS
            ) != PackageManager.PERMISSION_GRANTED
        ) {
            requestPermissions(
                arrayOf(Manifest.permission.POST_NOTIFICATIONS),
                100
            )
        }
    }
}