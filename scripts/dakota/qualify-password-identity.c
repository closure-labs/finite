// Disposable VM fixture. Report the four IDs without taking any arguments.
#include <stdio.h>
#include <unistd.h>

int main(void) {
    printf("%u %u %u %u\n", (unsigned)getuid(), (unsigned)geteuid(),
           (unsigned)getgid(), (unsigned)getegid());
    return 0;
}
