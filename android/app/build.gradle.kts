import java.io.File

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
}

val snapVersion = File(rootDir, "VERSION").readText().trim()
val parts = snapVersion.split(".").map { it.toIntOrNull() ?: 0 }
val ks = System.getenv("SNAP_KEYSTORE")

android {
    namespace = "app.snap.tether"
    compileSdk = 36

    defaultConfig {
        applicationId = "app.snap.tether"
        minSdk = 29                       // Android 10: Pictures/ folders without storage permission
        targetSdk = 36
        versionName = snapVersion
        versionCode = parts[0] * 10000 + parts.getOrElse(1) { 0 } * 100 + parts.getOrElse(2) { 0 }
        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"
    }

    signingConfigs {
        create("snap") {
            if (ks != null && File(ks).exists()) {
                storeFile = File(ks)
                storePassword = System.getenv("SNAP_KEYSTORE_PASSWORD")
                keyAlias = System.getenv("SNAP_KEY_ALIAS") ?: "snap"
                keyPassword = System.getenv("SNAP_KEYSTORE_PASSWORD")
            }
        }
    }

    buildTypes {
        getByName("debug") {
            // same key every build, so a new version installs over the old one
            if (ks != null && File(ks).exists()) signingConfig = signingConfigs.getByName("snap")
        }
        getByName("release") {
            // shrunk and optimised; signed afterwards with Snap's own key (kept off GitHub)
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
            if (ks != null && File(ks).exists()) signingConfig = signingConfigs.getByName("snap")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    buildFeatures { compose = true }
    testOptions { unitTests.isReturnDefaultValues = true }
}

dependencies {
    val composeBom = platform("androidx.compose:compose-bom:2026.06.01")
    implementation(composeBom)
    implementation("androidx.core:core-ktx:1.17.0")
    implementation("androidx.activity:activity-compose:1.12.4")
    implementation("androidx.lifecycle:lifecycle-runtime-ktx:2.10.0")
    implementation("androidx.lifecycle:lifecycle-viewmodel-compose:2.10.0")
    implementation("androidx.lifecycle:lifecycle-runtime-compose:2.10.0")
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.foundation:foundation")
    implementation("androidx.compose.material3:material3")
    implementation("androidx.compose.material:material-icons-extended")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.10.2")
    implementation("androidx.exifinterface:exifinterface:1.3.7")

    testImplementation("junit:junit:4.13.2")
    testImplementation("org.json:json:20240303")

    androidTestImplementation(composeBom)
    androidTestImplementation("androidx.test.ext:junit:1.3.0")
    androidTestImplementation("androidx.test:runner:1.7.0")
    androidTestImplementation("androidx.test:rules:1.7.0")
    androidTestImplementation("androidx.compose.ui:ui-test-junit4")
    debugImplementation("androidx.compose.ui:ui-test-manifest")
}

kotlin {
    compilerOptions { jvmTarget.set(org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17) }
}
