#ifndef SIM_YS_SIL_FORK_H
#define SIM_YS_SIL_FORK_H
/* Opt-in single-thread POSIX host snapshot. Use in a private working directory.
 * Return 1 in parent after all children, 0 in each continuation, -1 on error. */
#include <errno.h>
#include <stdio.h>
#include <unistd.h>
#include <fcntl.h>
#include <sys/wait.h>

static int sil_fork_branches(unsigned branches)
{
    if (!branches || branches>4096 || fflush(stdout) || ferror(stdout)) return -1;
    for (unsigned j=0;j<branches;j++) {
        pid_t pid=fork();
        if (pid<0) return -1;
        if (!pid) {
            char path[40];
            snprintf(path,sizeof path,"%u.in",j);
            if (!freopen(path,"r",stdin)) _exit(20);
            snprintf(path,sizeof path,"%u.csv",j);
            int fd=open(path,O_CREAT|O_EXCL|O_WRONLY,0600);
            if (fd<0 || dup2(fd,STDOUT_FILENO)<0) _exit(21);
            close(fd);
            return 0;
        }
        int status;
        pid_t got;
        do {
            got=waitpid(pid,&status,0);
        } while (got<0 && errno==EINTR);
        if (got!=pid || !WIFEXITED(status) || WEXITSTATUS(status)!=0) return -1;
    }
    return 1;
}
#endif
