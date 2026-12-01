"""Visible native splitters; no fixed maximum height on reading/editing areas."""
import tkinter as tk


def splitter(parent, horizontal=False):
    return tk.PanedWindow(parent, orient=tk.HORIZONTAL if horizontal else tk.VERTICAL,
                          sashwidth=9, sashrelief='raised', showhandle=True,
                          borderwidth=0, opaqueresize=True, height=200, width=400)


def add_panel(panes, panel, size=140):
    horizontal=str(panes.cget('orient'))=='horizontal'
    options={'minsize':80 if horizontal else 55,'stretch':'always'}
    options['width' if horizontal else 'height']=size
    panes.add(panel,**options)
    return panel


def sortable_columns(tree,numeric=()):
    """Click once ascending, again descending; reapply after live updates."""
    columns=tree['columns'];titles={key:tree.heading(key,'text') for key in columns}
    spec=[None,False]
    def apply():
        key,reverse=spec
        if key is None:return
        filled=[];empty=[]
        for ident in tree.get_children(''):
            value=tree.set(ident,key)
            if value=='':empty.append(ident);continue
            try:value=float(value) if key in numeric else str(value)
            except (TypeError,ValueError):empty.append(ident);continue
            filled.append((value,ident))
        ordered=[ident for value,ident in sorted(filled,key=lambda item:item[0],reverse=reverse)]+empty
        for i,ident in enumerate(ordered):tree.move(ident,'',i)
        for col in columns:tree.heading(col,text=titles[col]+((' ▼' if reverse else ' ▲') if col==key else ''))
    def click(key):
        spec[:]=[key,not spec[1] if spec[0]==key else False];apply()
    for key in columns:tree.heading(key,command=lambda col=key:click(col))
    return apply
