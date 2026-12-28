package io.github.anymeansai.mrpostman

import android.app.AlarmManager
import android.app.job.JobInfo
import android.app.job.JobParameters
import android.app.job.JobScheduler
import android.app.job.JobService
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.ServiceConnection
import android.os.IBinder

/**
 * Wakes the program up for a moment once a day, while something still has to go out: Zernio surely keeps a waiting video for
 * 7 days, and the program uploads it again after 2. A job and not an alarm: after an alarm Android does not let a program work
 * on for minutes, a job gets the time and the internet that it needs. Nobody sees anything of it, not even a notification.
 *
 * And the net under a swipe. While something still has to be handed over, there is a second job: should the phone end the program
 * in the middle of it, or be switched off, this one brings it back about a minute later to finish it.
 */
class Daily : JobService(), ServiceConnection {
    companion object {
        var now: Daily? = null  // while it is at it
        private var planned = true  // the moment once a day, until the program has said that it is not needed

        fun plan(context: Context, on: Boolean) {
            val jobs = context.getSystemService(JobScheduler::class.java)
            planned = on
            if (!on) {
                if (now?.job?.jobId != 1) jobs.cancel(1)  // or it would end the program in the middle of this very moment, see done
            } else if (jobs.getPendingJob(1) == null) jobs.schedule(  // a new one would begin the day from the start
                JobInfo.Builder(1, ComponentName(context, Daily::class.java))
                    .setPeriodic(AlarmManager.INTERVAL_DAY, AlarmManager.INTERVAL_HALF_DAY)  // in the second half of every day
                    .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY)
                    .setPersisted(true)  // also after the phone was off
                    .build())
        }

        /** A new one takes the place of the one before, which may have been waiting longer and longer. */
        fun soon(context: Context, on: Boolean) {
            val jobs = context.getSystemService(JobScheduler::class.java)
            if (now?.job?.jobId == 2) return  // it goes by Program.left when it is done
            if (!on) jobs.cancel(2)
            else jobs.schedule(
                JobInfo.Builder(2, ComponentName(context, Daily::class.java))
                    .setMinimumLatency(60_000)
                    .setBackoffCriteria(60_000, JobInfo.BACKOFF_POLICY_LINEAR)  // when it has to look again: a minute more each time
                    .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY)
                    .setPersisted(true)
                    .build())
        }
    }

    private var job: JobParameters? = null

    override fun onStartJob(job: JobParameters): Boolean {
        if (Program.running) {  // then it does all of this by itself. The net stays as long as something is left
            if (job.jobId == 2) jobFinished(job, Program.left)
            return job.jobId == 2
        }
        this.job = job
        now = this
        return bindService(Intent(this, Program::class.java), this, BIND_AUTO_CREATE)
    }

    /** All is done, or somebody has opened the app meanwhile. */
    fun done() {
        now = null
        jobFinished(job, job?.jobId == 2 && Program.left)
        if (!planned) getSystemService(JobScheduler::class.java).cancel(1)
        unbindService(this)
    }

    /** It took too long, the internet is gone, or nothing is left to do. What was begun goes on the next time. */
    override fun onStopJob(job: JobParameters): Boolean {
        if (now != null && this.job?.jobId == job.jobId) {
            now = null
            Program.stop()
            unbindService(this)
        }
        return job.jobId == 2 && Program.left
    }

    override fun onServiceConnected(name: ComponentName, binder: IBinder) {}

    override fun onServiceDisconnected(name: ComponentName) {}
}
