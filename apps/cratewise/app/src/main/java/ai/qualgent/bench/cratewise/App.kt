package ai.qualgent.bench.cratewise

import android.app.Application

class App : Application() {
    override fun onCreate() {
        super.onCreate()
        Store.open(this)
    }
}
