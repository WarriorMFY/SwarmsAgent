import org.jetbrains.kotlin.gradle.dsl.JvmTarget
import java.util.Properties

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
}

// 签名信息放在仓库外的 keystore.properties；文件不存在时 release 产物为未签名，不影响 debug
val keystorePropertiesFile = rootProject.file("keystore.properties")
val keystoreProperties = Properties().apply {
    if (keystorePropertiesFile.exists()) {
        keystorePropertiesFile.inputStream().use { load(it) }
    }
}
val hasReleaseKey = keystoreProperties.getProperty("storeFile") != null

android {
    namespace = "com.swarmflow.voiceagent"
    compileSdk = 36

    defaultConfig {
        applicationId = "com.swarmflow.voiceagent"
        minSdk = 26
        targetSdk = 36
        versionCode = 12
        versionName = "0.9.0"

        // sherpa-onnx 的 AAR 含 4 个 ABI 的 native lib，只留真机（arm64）和模拟器（x86_64）。
        // 出真机更新包时用 -PabiOnly=arm64，省掉 45MB 的 x86_64 库。
        val abiOnly = (project.findProperty("abiOnly") as String?)?.trim().orEmpty()
        ndk {
            abiFilters += when (abiOnly) {
                "arm64" -> listOf("arm64-v8a")
                "x86_64" -> listOf("x86_64")
                else -> listOf("arm64-v8a", "x86_64")
            }
        }
    }

    signingConfigs {
        if (hasReleaseKey) {
            create("release") {
                storeFile = rootProject.file(keystoreProperties.getProperty("storeFile"))
                storePassword = keystoreProperties.getProperty("storePassword")
                keyAlias = keystoreProperties.getProperty("keyAlias")
                keyPassword = keystoreProperties.getProperty("keyPassword")
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            signingConfig = signingConfigs.findByName("release")
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_21
        targetCompatibility = JavaVersion.VERSION_21
    }

    buildFeatures {
        compose = true
        // debug 包需要读 BuildConfig.DEBUG 开关（文字注入的调试入口）
        buildConfig = true
    }

    testOptions {
        unitTests.isReturnDefaultValues = true
    }

    androidResources {
        // 离线识别模型已经是 zip，再让 aapt 压一遍只是白费解压时间
        noCompress += "zip"
    }
}

kotlin {
    compilerOptions {
        jvmTarget.set(JvmTarget.JVM_21)
    }
}

dependencies {
    implementation(platform("androidx.compose:compose-bom:2024.09.00"))
    implementation("androidx.core:core-ktx:1.13.1")
    implementation("androidx.activity:activity-compose:1.9.3")
    implementation("androidx.lifecycle:lifecycle-viewmodel-compose:2.8.7")
    implementation("androidx.lifecycle:lifecycle-runtime-compose:2.8.7")
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.ui:ui-tooling-preview")
    implementation("androidx.compose.material3:material3")
    implementation("androidx.compose.material:material-icons-core")
    debugImplementation("androidx.compose.ui:ui-tooling")

    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.9.0")
    implementation("com.squareup.okhttp3:okhttp:4.12.0")
    // 端内离线语音识别：自带中文模型，不依赖系统的 SpeechRecognizer / Google 服务
    implementation("com.alphacephei:vosk-android:0.3.47")
    // 端内离线语音播报：Android 上没发布到 Maven，只能拿官方 release 里的 AAR
    implementation(files("libs/sherpa-onnx-2.0.3.aar"))
    implementation("androidx.security:security-crypto:1.1.0-alpha06")

    testImplementation("junit:junit:4.13.2")
    // 单元测试里给 org.json 提供真实实现，避免 Android stub 抛 "Stub!"
    testImplementation("org.json:json:20231013")
}
