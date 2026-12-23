package com.frankenstein.explorer;

import android.app.Activity;
import android.app.ActivityManager;
import android.content.ContentValues;
import android.content.Context;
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
        setContentView(screen);
        new Thread(new Runnable() {
            @Override public void run() { scan(); }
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
            root.put("schema",1).put("app","Frankenstein Explorer 0.1");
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
            show("EXPLORER 0.1\n"+(b==null?"":b.optString("hardware"))+
                "\nRAM "+(m==null?"?":m.optLong("total_bytes")/1048576)+" MiB"+
                "\n"+(d==null?"?":d.optInt("width_px")+" x "+d.optInt("height_px"))+
                "\nREPORT SAVED\n"+(path.startsWith("Download")?"DOWNLOAD":"APP FILES"));
        }catch(Exception e){show("EXPLORER\nERROR\n"+e.getClass().getSimpleName());}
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
