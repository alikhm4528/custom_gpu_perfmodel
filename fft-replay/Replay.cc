#include <omnetpp.h>
#include <algorithm>
#include <array>
#include <cmath>
#include <fstream>
#include <sstream>
#include <tuple>
#include <vector>

using namespace omnetpp;
using namespace std;
using Point = cFigure::Point;

struct Hop { int node, enter, leave; };
struct Packet {
    int id, start, end, phase;
    vector<Hop> hops;
};

class Replay : public cSimpleModule {
    cMessage *tick = nullptr;
    cCanvas *canvas = nullptr;
    vector<Packet> packets;
    vector<const Packet*> activePackets;
    size_t nextPacket = 0, delivered = 0;
    int cyclesPerFrame = 1;
    int nodes = 0, gateway = 32;
    array<Point,41> pos;
    array<cTextFigure*,41> counts{};
    vector<cOvalFigure*> dots;
    cTextFigure *status = nullptr;
    cTextFigure *detail = nullptr;
    int cycle = 0, last = 0, focus = -1;
    const char *colors[3] = {"#40d9ff", "#ffba4b", "#70efa4"};

    void readTrace() {
        ifstream csv("fft_packets.csv"), departures("departures.txt");
        string line;
        getline(csv,line);
        while (getline(csv,line)) {
            replace(line.begin(),line.end(),',',' ');
            replace(line.begin(),line.end(),'@',' ');
            istringstream row(line);
            Packet p;
            int src,dst,id,latency;
            string phase;
            if (!(row >> p.id >> phase >> src >> dst >> p.start) ||
                !(departures >> id) || id != p.id)
                throw cRuntimeError("Mismatched trace and departures");
            p.phase = phase=="input" ? 0 : phase=="exchange" ? 1 : 2;
            while (true) {
                Hop h;
                if (!(row >> h.node >> h.enter) || !(departures >> h.leave) ||
                    h.node<0 || h.node>=nodes || h.leave<h.enter ||
                    (!p.hops.empty() && h.enter<=p.hops.back().leave))
                    throw cRuntimeError("Bad hop in packet %d",id);
                p.hops.push_back(h);
                if (h.node==dst) break;
                string arrow;
                if (!(row>>arrow) || arrow!="->") throw cRuntimeError("Bad route");
            }
            if (!(row>>p.end>>latency) || p.end-p.start!=latency ||
                p.hops.front().node!=src || p.hops.back().leave>p.end)
                throw cRuntimeError("Invalid packet %d",id);
            if (focus>=0 && id!=focus) continue;
            packets.push_back(p);
            last=max(last,p.end);
        }
        if (packets.empty()) throw cRuntimeError("No matching packets");
        sort(packets.begin(), packets.end(), [](const Packet& a, const Packet& b) {
            return tie(a.start, a.id) < tie(b.start, b.id);
        });
        if (focus>=0) cycle=packets.front().start;
    }

    cTextFigure *label(double x,double y,string text,int size,const char *color="#eff6ff") {
        auto f=new cTextFigure();
        f->setText(text.c_str());
        f->setFont(cFigure::Font("Sans",size));
        f->setColor(color);
        f->setPosition({x,y});
        f->setAnchor(cFigure::ANCHOR_CENTER);
        f->setZIndex(5);
        canvas->addFigure(f);
        return f;
    }

    void layout() {
        ifstream links("fabric.txt");
        bool legacy=!links;
        if(legacy) links.open("links.txt");
        vector<tuple<int,int,int>> edges;
        int a,b,lanes;
        while(links>>a>>b){
            lanes=a<32?1:2;
            if(!legacy && !(links>>lanes)) throw cRuntimeError("Missing lane count");
            nodes=max(nodes,1+max(a,b));
            edges.emplace_back(a,b,lanes);
        }
        if((nodes!=9 && nodes!=27 && nodes!=37 && nodes!=41) || edges.empty()) throw cRuntimeError("Invalid replay fabric");
        gateway = nodes==9 ? 8 : nodes==27 ? 24 : 32;
        if(nodes==9){
            pos[gateway]={480,350};
            for(int i=0;i<8;i++)
                pos[i]={i<4?145.0:815.0,155.0+130*(i%4)};
        } else pos[gateway]={480,108};
        int groups=nodes-gateway-1, perGroup=groups ? gateway/groups : 0;
        array<int,8> used{};
        for(int g=0;g<groups;g++){
            double y=groups==2?350:groups==4?244+250*(g/2):179+124*(g/2);
            pos[gateway+1+g]={g%2?683.0:277.0,y};
        }
        for(auto [src,dst,width]:edges){
            if(groups && src<gateway){
                int g=dst-gateway-1, k=used.at(g)++;
                pos.at(src)={g%2?907.0:53.0,pos.at(dst).y+(k-(perGroup-1)*0.5)*29};
            }
            auto f=new cLineFigure();
            f->setStart(pos.at(src));
            f->setEnd(pos.at(dst));
            f->setLineWidth(width==1?1.5:4);
            f->setLineColor(src<gateway?"#506782":"#657d99");
            canvas->addFigure(f);
        }
        for(int i=0;i<nodes;i++){
            auto p=pos[i];
            double w=i<gateway?66:132, h=i<gateway?24:50;
            auto box=new cRectangleFigure();
            box->setBounds({p.x-w/2,p.y-h/2,w,h});
            box->setCornerRadius(6);
            box->setFilled(true);
            box->setFillColor(i<gateway?"#1a3249":"#263f60");
            box->setLineColor("#809bb9");
            canvas->addFigure(box);
            string name=i<gateway?"":i==gateway?"Gateway ":"Router ";
            label(p.x,p.y-(i<gateway?0:9),name+to_string(i),i<gateway?10:12);
            counts[i]=label(p.x,p.y+12,"",9,"#ffdc9a");
        }
        status=label(446,25,"",14);
        label(285,57,"● Input",11,colors[0]);
        label(470,57,"● Exchange",11,colors[1]);
        label(650,57,"● Output",11,colors[2]);
        detail=label(480,634,"",11);
    }

    void frame() {
        array<int,41> waiting{};
        int moving=0;
        while (nextPacket < packets.size() && packets[nextPacket].start <= cycle)
            activePackets.push_back(&packets[nextPacket++]);
        auto remaining = remove_if(activePackets.begin(), activePackets.end(),
                                   [&](const Packet* p) { return p->end <= cycle; });
        delivered += distance(remaining, activePackets.end());
        activePackets.erase(remaining, activePackets.end());
        string state;
        for(const auto* packet:activePackets){
            const auto& p = *packet;
            Point at=pos[p.hops.front().node];
            bool transit=false;
            int node=p.hops.front().node;
            for(size_t j=0;j<p.hops.size();j++){
                const auto& h=p.hops[j];
                at=pos[h.node];
                if(cycle<h.leave || j+1==p.hops.size()){
                    node=h.node;
                    waiting[node]++;
                    state="At node "+to_string(h.node);
                    break;
                }
                const auto& next=p.hops[j+1];
                if(cycle>=next.enter) continue;
                double t=double(cycle-h.leave)/(next.enter-h.leave);
                auto to=pos[next.node];
                double dx=to.x-at.x,dy=to.y-at.y;
                double offset=4/hypot(dx,dy);
                at={at.x+t*dx-offset*dy,at.y+t*dy+offset*dx};
                transit=true;
                state=to_string(h.node)+" → "+to_string(next.node);
                break;
            }
            // Aggregate coincident packets in routers to keep the labels readable.
            if(!transit){
                if(waiting[node]>1) continue;
                at.y-=node<gateway?10:23;
            }
            if(moving==int(dots.size())){
                auto f=new cOvalFigure();
                f->setFilled(true);
                f->setLineColor("#101c30");
                f->setZIndex(4);
                canvas->addFigure(f);
                dots.push_back(f);
            }
            auto dot=dots[moving++];
            double r=focus>=0?6:3.4;
            dot->setBounds({at.x-r,at.y-r,2*r,2*r});
            dot->setFillColor(colors[p.phase]);
            dot->setVisible(true);
        }
        for(size_t j=moving;j<dots.size();j++) dots[j]->setVisible(false);
        for(int i=gateway;i<nodes;i++)
            counts[i]->setText((to_string(waiting[i])+" at node").c_str());
        string summary="Cycle "+to_string(cycle)+" / "+to_string(last)+"     ·     Active "+to_string(activePackets.size())
            +"     ·     Delivered "+to_string(delivered)+" / "+to_string(packets.size());
        status->setText(summary.c_str());
        if(focus>=0)
            state="Packet "+to_string(focus)+"    ·    "+(delivered?string("Delivered"):state);
        else state="Thin links   1 GTY lane                 Thick links   2 GTY lanes";
        detail->setText(state.c_str());
    }

    void initialize() override {
        focus=par("packetId").intValue();
        cyclesPerFrame=par("cyclesPerFrame").intValue();
        if(cyclesPerFrame<1) throw cRuntimeError("cyclesPerFrame must be positive");
        canvas=getParentModule()->getCanvas();
        canvas->setAnimationSpeed(2e-9*par("cyclesPerSecond").doubleValue(),this);
        layout();
        readTrace();
        frame();
        tick=new cMessage("cycle");
        scheduleNext();
    }

    void scheduleNext() {
        if(cycle<last)
            scheduleAfter(SimTime(2LL * min(cyclesPerFrame, last-cycle),SIMTIME_NS),tick);
    }

    void handleMessage(cMessage *) override {
        cycle += min(cyclesPerFrame, last-cycle);
        frame();
        if(cycle<last) scheduleNext();
        else EV_INFO<<"Delivered "<<packets.size()<<" packets at cycle "<<cycle<<endl;
    }

  public:
    ~Replay() override {cancelAndDelete(tick);}
};
Define_Module(Replay);
