package com.frankenstein.explorer;

import android.app.Activity;
import android.app.ActivityManager;
import android.content.ContentValues;
import android.content.Context;
import android.content.Intent;
import android.widget.Button;
import android.widget.LinearLayout;
import android.view.View;
import java.io.InputStream;
import java.io.FileInputStream;
import java.util.zip.ZipEntry;
import java.util.zip.ZipOutputStream;
import java.security.MessageDigest;
import android.content.pm.ApplicationInfo;
import android.content.pm.FeatureInfo;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.hardware.Sensor;
import android.hardware.SensorManager;
import android.hardware.camera2.CameraCharacteristics;
import android.hardware.camera2.CameraManager;
import android.hardware.camera2.params.StreamConfigurationMap;
import android.media.AudioDeviceInfo;
import android.media.AudioManager;
import android.net.ConnectivityManager;
import android.net.NetworkCapabilities;
import android.net.Uri;
import android.os.BatteryManager;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.os.StatFs;
import android.provider.MediaStore;
import android.util.DisplayMetrics;
import android.util.Size;
import android.view.Gravity;
import android.view.WindowManager;
import android.widget.TextView;
import org.json.JSONArray;
import org.json.JSONObject;
import java.io.BufferedReader;
import java.io.File;
import java.io.FileOutputStream;
import java.io.FileReader;
import java.io.OutputStream;
import java.util.Arrays;

public class MainActivity extends Activity {
    private TextView screen;
    private Button exportButton;
    private static final String[] EXPORT_PACKAGES={"com.qidi.glass.ota","com.qidi.glass.settings","com.qidi.glass.screen.cast","com.qidi.glass.connect.service","com.qidi.glass.client.system","com.qidi.glass.launcher"};
    private static final long EXPORT_LIMIT=128L*1024*1024;
    private interface Probe { Object run() throws Exception; }
    private void probe(JSONObject root, String name, Probe p) {
        try { root.put(name,p.run()); }
        catch (Exception e) {
            try { root.put(name,new JSONObject().put("error",e.getClass().getSimpleName())); }
            catch (Exception ignored) {}
        }
    }
    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().setFlags(WindowManager.LayoutParams.FLAG_FULLSCREEN,
                WindowManager.LayoutParams.FLAG_FULLSCREEN);
        screen=new TextView(this);
        screen.setGravity(Gravity.CENTER);
        screen.setTextColor(Color.WHITE);
        screen.setBackgroundColor(Color.BLACK);
        screen.setTextSize(16);
        screen.setText("FRANKENSTEIN\nEXPLORER\nSCANNING...");
        LinearLayout layout=new LinearLayout(this);
        layout.setOrientation(LinearLayout.VERTICAL);
        layout.setBackgroundColor(Color.BLACK);
        layout.addView(screen,new LinearLayout.LayoutParams(-1,0,1));
        exportButton=new Button(this);
        exportButton.setText("EXPORT QIDI APKs");
        exportButton.setEnabled(false);
        exportButton.setFocusable(true);
        exportButton.setOnClickListener(new View.OnClickListener(){
            @Override public void onClick(View v){startExport();}
        });
        layout.addView(exportButton);
        Button settings=new Button(this); settings.setText("ANDROID SETTINGS"); settings.setFocusable(true);
        settings.setOnClickListener(new View.OnClickListener(){
            @Override public void onClick(View v){openSettings("android.settings.SETTINGS");}
        }); layout.addView(settings);
        Button developer=new Button(this); developer.setText("DEVELOPER OPTIONS"); developer.setFocusable(true);
        developer.setOnClickListener(new View.OnClickListener(){
            @Override public void onClick(View v){openSettings("android.settings.APPLICATION_DEVELOPMENT_SETTINGS");}
        }); layout.addView(developer);
        Button about=new Button(this); about.setText("ABOUT DEVICE"); about.setFocusable(true);
        about.setOnClickListener(new View.OnClickListener(){
            @Override public void onClick(View v){openSettings("android.settings.DEVICE_INFO_SETTINGS");}
        }); layout.addView(about);
        setContentView(layout);
        settings.requestFocus();
        new Thread(new Runnable() {
            @Override public void run() { try{scan();}finally{enableExport();} }
        }).start();
    }
    private void show(final String s) {
        runOnUiThread(new Runnable() {
            @Override public void run() { if (!isFinishing()) screen.setText(s); }
        });
    }
    private void scan() {
        final JSONObject root=new JSONObject();
        try {
            root.put("schema",1).put("app","Frankenstein Explorer 0.2");
            probe(root,"build",new Probe(){public Object run() throws Exception {
                JSONObject j=new JSONObject();
                j.put("manufacturer",Build.MANUFACTURER).put("model",Build.MODEL)
                 .put("brand",Build.BRAND).put("device",Build.DEVICE)
                 .put("product",Build.PRODUCT).put("board",Build.BOARD)
                 .put("hardware",Build.HARDWARE).put("android",Build.VERSION.RELEASE)
                 .put("sdk",Build.VERSION.SDK_INT).put("abis",new JSONArray(Arrays.asList(Build.SUPPORTED_ABIS)));
                for(String f:new String[]{"SOC_MODEL","SOC_MANUFACTURER"}) {
                    try {j.put(f,String.valueOf(Build.class.getField(f).get(null)));} catch(Exception ignored){}
                }
                return j;
            }});
            probe(root,"cpu",new Probe(){public Object run() throws Exception {
                JSONObject j=new JSONObject().put("available_processors",Runtime.getRuntime().availableProcessors());
                JSONArray lines=new JSONArray();
                try(BufferedReader r=new BufferedReader(new FileReader("/proc/cpuinfo"))) {
                    String line;
                    while((line=r.readLine())!=null && lines.length()<100) {
                        String key=line.split(":",2)[0].trim();
                        if(Arrays.asList("Hardware","model name","Processor","CPU architecture","CPU implementer","CPU part","CPU variant","Features").contains(key)) lines.put(line.trim());
                    }
                } catch(Exception e){j.put("cpuinfo_error",e.getClass().getSimpleName());}
                j.put("cpuinfo",lines);
                return j;
            }});
            probe(root,"memory",new Probe(){public Object run() throws Exception {
                ActivityManager am=(ActivityManager)getSystemService(ACTIVITY_SERVICE);
                ActivityManager.MemoryInfo m=new ActivityManager.MemoryInfo(); am.getMemoryInfo(m);
                return new JSONObject().put("total_bytes",m.totalMem).put("available_bytes",m.availMem)
                    .put("app_heap_class_mib",am.getMemoryClass());
            }});
            probe(root,"display",new Probe(){public Object run() throws Exception {
                DisplayMetrics m=new DisplayMetrics();
                android.view.Display d=getWindowManager().getDefaultDisplay(); d.getRealMetrics(m);
                return new JSONObject().put("width_px",m.widthPixels).put("height_px",m.heightPixels)
                    .put("density_dpi",m.densityDpi).put("refresh_hz",d.getRefreshRate())
                    .put("rotation",d.getRotation());
            }});
            probe(root,"cameras",new Probe(){public Object run() throws Exception {
                CameraManager cm=(CameraManager)getSystemService(Context.CAMERA_SERVICE);
                JSONArray a=new JSONArray();
                for(String id:cm.getCameraIdList()){
                    JSONObject j=new JSONObject().put("id",id);
                    try {
                        CameraCharacteristics c=cm.getCameraCharacteristics(id);
                        j.put("facing",c.get(CameraCharacteristics.LENS_FACING))
                         .put("hardware_level",c.get(CameraCharacteristics.INFO_SUPPORTED_HARDWARE_LEVEL))
                         .put("pixel_array",String.valueOf(c.get(CameraCharacteristics.SENSOR_INFO_PIXEL_ARRAY_SIZE)));
                        StreamConfigurationMap map=c.get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP);
                        JSONArray sizes=new JSONArray();
                        if(map!=null){
                            Size[] ss=map.getOutputSizes(android.graphics.ImageFormat.JPEG);
                            if(ss!=null)for(Size z:ss)if(sizes.length()<40)sizes.put(z.toString());
                        }
                        j.put("jpeg_sizes",sizes);
                    }catch(Exception e){j.put("error",e.getClass().getSimpleName());}
                    a.put(j);
                }
                return a;
            }});
            probe(root,"sensors",new Probe(){public Object run() throws Exception {
                SensorManager sm=(SensorManager)getSystemService(SENSOR_SERVICE);
                JSONArray a=new JSONArray();
                for(Sensor s:sm.getSensorList(Sensor.TYPE_ALL)){
                    a.put(new JSONObject().put("name",s.getName()).put("vendor",s.getVendor())
                        .put("type",s.getType()).put("string_type",s.getStringType())
                        .put("min_delay_us",s.getMinDelay()).put("wake_up",s.isWakeUpSensor())
                        .put("max_range",s.getMaximumRange()).put("resolution",s.getResolution()));
                }
                return a;
            }});
            probe(root,"audio",new Probe(){public Object run() throws Exception {
                AudioManager am=(AudioManager)getSystemService(AUDIO_SERVICE);
                JSONArray a=new JSONArray();
                for(AudioDeviceInfo d:am.getDevices(AudioManager.GET_DEVICES_ALL)){
                    JSONArray rates=new JSONArray(); for(int v:d.getSampleRates())rates.put(v);
                    JSONArray channels=new JSONArray(); for(int v:d.getChannelCounts())channels.put(v);
                    a.put(new JSONObject().put("type",d.getType()).put("input",d.isSource())
                        .put("output",d.isSink()).put("sample_rates",rates).put("channel_counts",channels));
                }
                return a;
            }});
            probe(root,"network",new Probe(){public Object run() throws Exception {
                ConnectivityManager cm=(ConnectivityManager)getSystemService(CONNECTIVITY_SERVICE);
                NetworkCapabilities c=cm.getNetworkCapabilities(cm.getActiveNetwork());
                JSONObject j=new JSONObject().put("active",c!=null);
                if(c!=null)j.put("wifi",c.hasTransport(NetworkCapabilities.TRANSPORT_WIFI))
                    .put("ethernet",c.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET))
                    .put("bluetooth",c.hasTransport(NetworkCapabilities.TRANSPORT_BLUETOOTH))
                    .put("internet_capability",c.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET));
                return j;
            }});
            probe(root,"battery",new Probe(){public Object run() throws Exception {
                BatteryManager b=(BatteryManager)getSystemService(BATTERY_SERVICE);
                return new JSONObject().put("percent",b.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY));
            }});
            probe(root,"storage",new Probe(){public Object run() throws Exception {
                StatFs fs=new StatFs(Environment.getDataDirectory().getPath());
                return new JSONObject().put("total_bytes",fs.getTotalBytes()).put("available_bytes",fs.getAvailableBytes());
            }});
            probe(root,"features",new Probe(){public Object run() throws Exception {
                JSONArray a=new JSONArray();
                for(FeatureInfo f:getPackageManager().getSystemAvailableFeatures())if(f.name!=null)a.put(f.name);
                return a;
            }});
            probe(root,"visible_system_apps",new Probe(){public Object run() throws Exception {
                JSONArray a=new JSONArray(); PackageManager pm=getPackageManager();
                for(ApplicationInfo i:pm.getInstalledApplications(0)){
                    if((i.flags&ApplicationInfo.FLAG_SYSTEM)!=0 || i.packageName.startsWith("com.qidi.")) {
                        JSONObject j=new JSONObject().put("package",i.packageName);
                        try{j.put("version",pm.getPackageInfo(i.packageName,0).versionName);}catch(Exception ignored){}
                        a.put(j);
                    }
                }
                return a;
            }});
            root.put("limitations","No recordings, camera frames, account identifiers, serials, Wi-Fi names or network addresses. Package list is visibility-limited.");
            String name="frankenstein-explorer-"+System.currentTimeMillis()+".json";
            String path=save(name,root.toString(2).getBytes("UTF-8"));
            JSONObject m=root.optJSONObject("memory"),d=root.optJSONObject("display"),b=root.optJSONObject("build");
            show("EXPLORER 0.2\n"+(b==null?"":b.optString("hardware"))+
                "\nRAM "+(m==null?"?":m.optLong("total_bytes")/1048576)+" MiB"+
                "\n"+(d==null?"?":d.optInt("width_px")+" x "+d.optInt("height_px"))+
                "\nREPORT SAVED\n"+(path.startsWith("Download")?"DOWNLOAD":"APP FILES"));
        }catch(Exception e){show("EXPLORER\nERROR\n"+e.getClass().getSimpleName());}
    }
    private void enableExport(){
        runOnUiThread(new Runnable(){@Override public void run(){
            if(!isFinishing()){exportButton.setEnabled(true); exportButton.requestFocus();}
        }});
    }
    private void openSettings(String action){
        try {
            Intent i=new Intent(action);
            i.setPackage("com.android.settings");
            startActivity(i);
        }catch(Exception e){show("SETTINGS UNAVAILABLE\n"+e.getClass().getSimpleName());}
    }
    private void startExport(){
        exportButton.setEnabled(false);
        show("EXPORTING APKs...\nKEEP APP OPEN");
        new Thread(new Runnable(){@Override public void run(){
            try {exportApks();}
            catch(Exception e){show("EXPORT ERROR\n"+e.getClass().getSimpleName());}
            finally{enableExport();}
        }}).start();
    }
    private String shaHex(byte[] data){
        StringBuilder s=new StringBuilder();
        for(byte b:data)s.append(String.format(java.util.Locale.US,"%02x",b&255));
        return s.toString();
    }
    private void exportApks() throws Exception{
        File dir=getExternalFilesDir(null);
        if(dir==null)throw new IllegalStateException("External files unavailable");
        String name="frankenstein-apks-"+System.currentTimeMillis()+".zip";
        File temp=new File(dir,name+".part");
        JSONArray files=new JSONArray(), skipped=new JSONArray();
        long total=0;
        int count=0;
        byte[] buffer=new byte[65536];
        try{
            try(ZipOutputStream zip=new ZipOutputStream(new FileOutputStream(temp))){
                zip.setLevel(0); // APKs are already compressed.
                for(String pkg:EXPORT_PACKAGES){
                    ApplicationInfo info;
                    try{info=getPackageManager().getApplicationInfo(pkg,0);}
                    catch(Exception e){skipped.put(new JSONObject().put("package",pkg).put("reason",e.getClass().getSimpleName()));continue;}
                    java.util.ArrayList<String> paths=new java.util.ArrayList<String>();
                    paths.add(info.sourceDir);
                    if(info.splitSourceDirs!=null)paths.addAll(Arrays.asList(info.splitSourceDirs));
                    for(int i=0;i<paths.size();i++){
                        String path=paths.get(i);
                        if(path==null){skipped.put(new JSONObject().put("package",pkg).put("reason","No APK path"));continue;}
                        File src=new File(path); long size=src.length();
                        if(!src.isFile() || !src.canRead() || size<=0 || size>EXPORT_LIMIT-total){
                            skipped.put(new JSONObject().put("package",pkg).put("reason","Unreadable or size limit").put("part",i));continue;
                        }
                        InputStream opened;
                        try{opened=new FileInputStream(src);}
                        catch(Exception e){skipped.put(new JSONObject().put("package",pkg).put("reason",e.getClass().getSimpleName()).put("part",i));continue;}
                        String entry=pkg+"/"+(i==0?"base.apk":"split-"+i+".apk");
                        MessageDigest digest=MessageDigest.getInstance("SHA-256"); long read=0;
                        try(InputStream in=opened){
                            zip.putNextEntry(new ZipEntry(entry));
                            int n;
                            while((n=in.read(buffer))!=-1){
                                if(read+n>size || total+read+n>EXPORT_LIMIT)throw new IllegalStateException("APK size changed");
                                zip.write(buffer,0,n); digest.update(buffer,0,n);read+=n;
                            }
                            if(read!=size)throw new IllegalStateException("APK size changed");
                            zip.closeEntry();
                        }
                        total+=read;count++;
                        files.put(new JSONObject().put("package",pkg).put("entry",entry).put("size",read).put("sha256",shaHex(digest.digest())));
                        show("EXPORTING APKs\n"+count+" FILES\n"+(total/1048576)+" MiB");
                    }
                }
                JSONObject index=new JSONObject().put("schema",1).put("files",files).put("skipped",skipped);
                zip.putNextEntry(new ZipEntry("manifest.json"));zip.write(index.toString(2).getBytes("UTF-8"));zip.closeEntry();
            }
            File completed=new File(dir,name);
            if(!temp.renameTo(completed))throw new IllegalStateException("Rename failed");
            String where="APP FILES";
            Uri uri=null;
            try{
                ContentValues v=new ContentValues();
                v.put(MediaStore.MediaColumns.DISPLAY_NAME,name);
                v.put(MediaStore.MediaColumns.MIME_TYPE,"application/zip");
                v.put("relative_path",Environment.DIRECTORY_DOWNLOADS);
                v.put("is_pending",1);
                uri=getContentResolver().insert(Uri.parse("content://media/external/downloads"),v);
                if(uri==null)throw new IllegalStateException("insert");
                try(InputStream in=new FileInputStream(completed);OutputStream out=getContentResolver().openOutputStream(uri)){
                    if(out==null)throw new IllegalStateException("openOutputStream");
                    int n;while((n=in.read(buffer))!=-1)out.write(buffer,0,n);
                }
                ContentValues done=new ContentValues();done.put("is_pending",0);
                if(getContentResolver().update(uri,done,null,null)<1)throw new IllegalStateException("publish");
                where="DOWNLOAD";
                completed.delete(); // Only our temporary export copy, never installed APKs.
            }catch(Exception e){
                if(uri!=null)try{getContentResolver().delete(uri,null,null);}catch(Exception ignored){}
                android.media.MediaScannerConnection.scanFile(this,new String[]{completed.getAbsolutePath()},null,null);
            }
            show("APK EXPORT SAVED\n"+count+" APKs\n"+(total/1048576)+" MiB\n"+where+"\nSKIPPED "+skipped.length());
        }finally{if(temp.exists())temp.delete();}
    }
    private String save(String name,byte[] data) throws Exception {
        Uri uri=null;
        try {
            // API 29+ MediaStore names, expressed without newer SDK stub constants.
            ContentValues v=new ContentValues();
            v.put(MediaStore.MediaColumns.DISPLAY_NAME,name);
            v.put(MediaStore.MediaColumns.MIME_TYPE,"application/json");
            v.put("relative_path",Environment.DIRECTORY_DOWNLOADS);
            v.put("is_pending",1);
            uri=getContentResolver().insert(Uri.parse("content://media/external/downloads"),v);
            if(uri==null)throw new IllegalStateException("MediaStore insert");
            try(OutputStream o=getContentResolver().openOutputStream(uri)){
                if(o==null)throw new IllegalStateException("openOutputStream");
                o.write(data);
            }
            ContentValues done=new ContentValues(); done.put("is_pending",0);
            if(getContentResolver().update(uri,done,null,null)<1)throw new IllegalStateException("publish");
            return "Download/"+name;
        }catch(Exception e){
            if(uri!=null)try{getContentResolver().delete(uri,null,null);}catch(Exception ignored){}
            File dir=getExternalFilesDir(null); if(dir==null)throw e;
            File f=new File(dir,name);
            try(FileOutputStream o=new FileOutputStream(f)){o.write(data);}
            android.media.MediaScannerConnection.scanFile(this,new String[]{f.getAbsolutePath()},null,null);
            return f.getAbsolutePath();
        }
    }
}
