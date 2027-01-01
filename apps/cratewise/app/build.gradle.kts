plugins {
    id("com.android.application")
}

android {
    namespace = "ai.qualgent.bench.cratewise"
    compileSdk = 36
    buildToolsVersion = "36.1.0"

    defaultConfig {
        applicationId = "ai.qualgent.bench.cratewise"
        minSdk = 26
        // 34: edge-to-edge drawing is not forced, so the system bars never cover a control.
        targetSdk = 34
        versionCode = 1
        versionName = "1.0"
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    lint {
        checkReleaseBuilds = false
    }

    testOptions {
        unitTests.isIncludeAndroidResources = true
        unitTests.all {
            // Inputs of a run that the script asks for (RouteTest.kt).
            it.systemProperty("qgb.sandbox", rootProject.file("build/qgb").path)
            it.systemProperty("qgb.routes", System.getenv("QGB_ROUTES") ?: "")
            it.outputs.upToDateWhen { false }
        }
    }
}

// Tests on the host only. The app itself has no dependency.
dependencies {
    testImplementation("junit:junit:4.13.2")
    testImplementation("org.robolectric:robolectric:4.16")
}
