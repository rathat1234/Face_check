package com.topst.facemonitor

import android.Manifest
import android.app.Notification
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Intent
import android.content.pm.ApplicationInfo
import android.content.pm.PackageManager
import android.os.Build
import android.util.Log

import com.google.firebase.messaging.FirebaseMessagingService
import com.google.firebase.messaging.RemoteMessage

class FcmService : FirebaseMessagingService() {

   override fun onRegistered(installationId: String) {

    super.onRegistered(installationId)

    getSharedPreferences("fcm", MODE_PRIVATE)
        .edit()
        .putString("fid", installationId)
        .apply()

    if (
        applicationInfo.flags and
        ApplicationInfo.FLAG_DEBUGGABLE != 0
    ) {
        Log.d("FCM", "FID: $installationId")
    }
}

    override fun onMessageReceived(message: RemoteMessage) {

        super.onMessageReceived(message)

        Log.d("FCM", "Message received")

        val title = message.notification?.title
            ?: message.data["title"]
            ?: "위험 상태 감지"

        val body = message.notification?.body
            ?: message.data["body"]
            ?: "대상자의 상태를 확인해주세요."

        showNotification(title, body)
    }

    private fun showNotification(
        title: String,
        body: String
    ) {

        if (
            Build.VERSION.SDK_INT >= 33 &&
            checkSelfPermission(
                Manifest.permission.POST_NOTIFICATIONS
            ) != PackageManager.PERMISSION_GRANTED
        ) {
            return
        }

        val intent = Intent(this, MainActivity::class.java)

        val pendingIntent = PendingIntent.getActivity(
            this,
            0,
            intent,
            PendingIntent.FLAG_UPDATE_CURRENT or
                PendingIntent.FLAG_IMMUTABLE
        )

        val notification = Notification.Builder(
            this,
            "risk_alert"
        )
            .setContentTitle(title)
            .setContentText(body)
            .setSmallIcon(
                android.R.drawable.ic_dialog_alert
            )
            .setContentIntent(pendingIntent)
            .setVisibility(Notification.VISIBILITY_PRIVATE)
            .setAutoCancel(true)
            .build()

        val manager = getSystemService(
            NotificationManager::class.java
        )

        manager.notify(
            System.currentTimeMillis().toInt(),
            notification
        )
    }
}