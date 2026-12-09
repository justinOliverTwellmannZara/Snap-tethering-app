/* Stand-in for libgphoto2's ptp2 session, built from libgphoto2's REAL ptp.h,
   so ptp_raw.py's structure layout and calls are checked against the genuine
   definitions. Simulates a Nikon answering GetLiveViewImg with a 384-byte
   header + JPEG, delivered in several USB-sized pieces. */
#include <stdlib.h>
#include <string.h>
#include <stdio.h>
#include "ptp.h"

struct _CameraPrivateLibrary { PTPParams params; int checkevents; };
struct FakeCamera { void *port, *fs, *functions; struct _CameraPrivateLibrary *pl; void *pc; };

static uint32_t last_req_tid; static uint16_t last_req_code; static int calls_sendreq, calls_getresp;
static int fx = 3680, fy = 2456, focused_flag = 0; static int notliveview = 0;
static unsigned char jpeg[] = {0xff,0xd8,0xff,0xe0, 1,2,3,4,5,6,7,8, 0xff,0xd9};

static uint16_t f_sendreq(PTPParams *p, PTPContainer *req, int dataphase) {
  calls_sendreq++; last_req_tid = req->Transaction_ID; last_req_code = req->Code;
  if (req->SessionID != p->session_id) return PTP_RC_GeneralError;
  return PTP_RC_OK;
}
static void be16(unsigned char *b, int o, int v) { b[o] = (v >> 8) & 255; b[o+1] = v & 255; }
static uint16_t f_getdata(PTPParams *p, PTPContainer *c, PTPDataHandler *h) {
  if (notliveview) return PTP_RC_OK; /* no data; response says NotLiveView */
  unsigned char buf[384 + sizeof jpeg]; memset(buf, 0, sizeof buf);
  be16(buf, 8, 640); be16(buf, 10, 424); be16(buf, 12, 7360); be16(buf, 14, 4912);
  be16(buf, 24, 368); be16(buf, 26, 491); be16(buf, 28, fx); be16(buf, 30, fy); buf[48] = focused_flag ? 2 : 1;
  memcpy(buf + 384, jpeg, sizeof jpeg);
  unsigned long off = 0, n = sizeof buf;
  while (off < n) { unsigned long k = (n - off > 100) ? 100 : n - off; h->putfunc(p, h->priv, k, buf + off); off += k; }
  return PTP_RC_OK;
}
static uint16_t f_getresp(PTPParams *p, PTPContainer *r) {
  calls_getresp++; r->Code = notliveview ? PTP_RC_NIKON_NotLiveView : PTP_RC_OK; r->Transaction_ID = last_req_tid; r->Nparam = 0;
  return PTP_RC_OK;
}
struct FakeCamera *make_camera(void) {
  struct FakeCamera *c = calloc(1, sizeof *c);
  c->port = (void*)1; c->fs = (void*)1; c->functions = (void*)1;
  c->pl = calloc(1, sizeof *c->pl);
  PTPParams *p = &c->pl->params;
  p->byteorder = PTP_DL_LE; p->maxpacketsize = 512;
  p->sendreq_func = f_sendreq; p->getdata_func = f_getdata; p->getresp_func = f_getresp;
  p->data = (void*)1; p->session_id = 1; p->transaction_id = 57;
  return c;
}
void libgphoto2_does_something(struct FakeCamera *c) { c->pl->params.transaction_id += 2; }
uint32_t tid(struct FakeCamera *c) { return c->pl->params.transaction_id; }
uint32_t last_tid(void) { return last_req_tid; }
uint16_t last_code(void) { return last_req_code; }
void set_focus(int x, int y, int f) { fx = x; fy = y; focused_flag = f; }
void set_notliveview(int v) { notliveview = v; }
size_t sizeof_params_head(void) { return offsetof(PTPParams, session_id) + 4; }
size_t off_tid(void) { return offsetof(PTPParams, transaction_id); }
size_t off_data(void) { return offsetof(PTPParams, data); }
size_t sizeof_container(void) { return sizeof(PTPContainer); }
size_t sizeof_handler(void) { return sizeof(PTPDataHandler); }
