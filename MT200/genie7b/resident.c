#include <stdio.h>
#include <stdint.h>
#include <poll.h>
#include <stdlib.h>
#include <unistd.h>
#include <string.h>
#include <sys/file.h>
#include <fcntl.h>
#include <GenieDialog.h>

#define CHECK(expr) do {int rc=(expr); if(rc){fprintf(stderr,"%s failed (%d)\n",#expr,rc);return 1;}}while(0)
static char answer[32768];
static size_t used;
static void piece(const char *s, GenieDialog_SentenceCode_t code,const void *ctx) {
    (void)code; FILE *stream=(FILE *)ctx;
    if(!s) return;
    size_t len=strlen(s);
    if(len>=sizeof(answer)-used) _exit(3);
    memcpy(answer+used,s,len);
    used+=len;
    if(len && stream){
        fprintf(stream,"+%zu\n",len);
        fwrite(s,1,len,stream);
        fflush(stream);
    }
}
static void allocate(size_t n,const char **ptr){
    if(n>16777216 || !(*ptr=calloc(n+1,1))) _exit(4);
}
int main(void){
    int fd=open("deepseek-7b/cfg_spill0.json",O_RDONLY);
    if(fd<0 || flock(fd,LOCK_EX|LOCK_NB))return 2;
    char cfg[65536]={0},prompt[8193],line[64];
    if(read(fd,cfg,sizeof(cfg)-1)<=0)return 2;
    FILE *out=fdopen(dup(1),"w");
    if(!out || dup2(2,1)<0)return 2;
    GenieProfile_Handle_t prof=NULL;
    GenieDialogConfig_Handle_t config=NULL;
    GenieDialog_Handle_t dialog=NULL;
    CHECK(GenieProfile_create(NULL,&prof));
    CHECK(GenieDialogConfig_createFromJson(cfg,&config));
    CHECK(GenieDialogConfig_bindProfiler(config,prof));
    CHECK(GenieDialog_create(config,&dialog));
    fprintf(out,"READY\n");fflush(out);
    // Release the model when another workload needs RAM.
    struct pollfd input={STDIN_FILENO,POLLIN,0};
    for(;;){
        int rc=poll(&input,1,1000);
        if(rc<0)break;
        if(rc==0){
            FILE *mem=fopen("/proc/meminfo","r");
            unsigned long available=0;
            if(mem){
                while(fgets(line,sizeof(line),mem))
                    if(sscanf(line,"MemAvailable: %lu",&available)==1)break;
                fclose(mem);
            }
            if(available && available<2200000)break;
            continue;
        }
        if(!fgets(line,sizeof(line),stdin))break;
        unsigned n,k;
        if(sscanf(line,"%u %u",&n,&k)!=2 || !n || n>8192 || !k || k>256)return 2;
        if(fread(prompt,1,n,stdin)!=n)break;
        prompt[n]=0; used=0;
        CHECK(GenieDialog_setMaxNumTokens(dialog,k));
        CHECK(GenieDialog_query(dialog,prompt,GENIE_DIALOG_SENTENCE_COMPLETE,piece,out));
        const char *json=NULL;
        CHECK(GenieProfile_getJsonData(prof,allocate,&json));
        if(!json)return 3;
        CHECK(GenieDialog_reset(dialog));
        fprintf(out,"%zu %zu\n",used,strlen(json));
        fwrite(answer,1,used,out); fputs(json,out); fflush(out);
        free((void*)json);
    }
    CHECK(GenieDialog_free(dialog));
    CHECK(GenieDialogConfig_free(config));
    CHECK(GenieProfile_free(prof));
}
